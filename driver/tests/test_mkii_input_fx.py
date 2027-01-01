# SPDX-License-Identifier: GPL-2.0-only
"""Physical REC/MON and concurrent Virtual inserts on the simulated Twin."""

import re

import csrc
import khost
import test_mkii_live_insert as live


def input_source(monkeypatch):
    source = (live.live_source(monkeypatch) + live.direct_source(monkeypatch)
              + live.MULTI_HELPERS + live.DIRECT_HELPERS)
    # Pin synthetic recipes. Both hashes still cover every command, private
    # row and module. Neither uses a vendor binary.
    body = khost.body
    profiles = body('ua_mkii_classic.h')
    rows = [[1, 10, 0xffffffff, 0], [1, 56, 6, 0],
            *[[1, 4, 0x01000000 + k, 0] for k in range(20, 28)],
            [1, 66, 8, 0], [2, 4, 0x0a000014, 2], [1, 4, 0x0a000015, 2],
            [1, 5, 0x0a00003c, 0], [1, 30, 0x0a000040, 0], [1, 18, 0x0a000041, 0]]
    source += ('static struct ua_plugin_private phys_rows[] = {' +
               ','.join('{' + ','.join(map(str, r)) + '}' for r in rows) + '};\n')
    for mode, record in [('rec', True), ('mon', False)]:
        cmd = [0x14000a, 0, 0xa4, 0x40000000, 1, 1, 0x22, 2, 0x846, 2054,
               0x140008, 0x01000000, 4, 0x40000000, 1, 1, 0 if record else 4, 256,
               0x140004, 0x01000010, 0, 200,
               0x140006, 0x0a000001, 2, 1, 1, 4 if record else 0]
        pin = live.classic.recipe_pin(dict(
            render_id=2054, scratch=[512, 288, 0], private_rows=rows, commands=cmd,
            resources=[live.module(64, 0xf00001, 0x02000000, 3), live.module(60, 0xf00002, 1, 2)]))
        record_tag = r' \.record = true,' if record else ''
        profiles, count = re.subn(r'(\.id = 2054, \.input = true,' + record_tag +
                                  r'\s*\.pin = ")[0-9a-f]{64}', r'\g<1>' + pin, profiles)
        assert count == 1
        source += live.strips.c_words('phys_' + mode, cmd).replace('const ', '')
    monkeypatch.setattr(khost, 'body', lambda src: profiles if src == 'ua_mkii_classic.h' else body(src))
    return source


INPUT_HELPERS = r'''
static void check_mode(unsigned ch, const char *expected)
{
    mutex_lock(&dev.lock);
    assert(!strcmp(ua_mkii_input_mode(&host,ch),expected));
    mutex_unlock(&dev.lock);
}
static bool input_busy(unsigned ch, bool direct_on)
{
    mutex_lock(&dev.lock);
    bool busy=ua_mkii_input_busy(&host,ch,direct_on);
    mutex_unlock(&dev.lock);
    return busy;
}
static struct ua_plugin_instance physical(unsigned ch, bool rec)
{
    struct ua_plugin_instance q=lane_stage(0,2054);
    uintptr_t p=(uintptr_t)(rec ? phys_rec : phys_mon);
    q.reserved[0]=0x00200000 | ch;
    q.reserved[1]=ARRAY_SIZE(phys_rec);
    q.reserved[2]=(u32)p;
    q.reserved[3]=(u64)p>>32;
    q.n_private=ARRAY_SIZE(phys_rows);
    q.privates=(uintptr_t)phys_rows;
    return q;
}
static struct ua_plugin_instance route_reads(struct ua_plugin_instance q, unsigned ch,
                                             bool rec, bool started)
{
    u32 value;
    struct ua_plugin_instance read={
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_SERVICE, .handle=q.handle, .epoch=q.epoch,
        .reserved={0,0,0,0,1}, .privates=(uintptr_t)&value
    };
    struct ua_plugin_instance start={
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_START, .handle=q.handle, .epoch=q.epoch
    };
    const u32 addresses[]={7,9,0x01000004,0x0a000004}, expected[]={0x846,q.render_id,rec?0:4,rec?4:0};
    unsigned sent=nbells;
    read.reserved[0]=0x06000004;
    assert(SEND(read)==-EPERM && nbells==sent);
    for (unsigned i=0;i<4;i++) {
        check_mode(ch,"pending");
        assert(input_busy(ch,true));
        sent=nbells;
        assert(ua_mkii_direct_change(&dev,ch,true,1,++dev.mixer_rb_generation)<0);
        assert(sent==nbells && !dev.mkii_monitor.invalid);
        if (!started) assert(SEND(start)==-EPERM);
        read.reserved[0]=addresses[i];
        observed=expected[i];
        assert(!SEND(read) && value==observed);
    }
    return start;
}
static void check_route(struct ua_plugin_instance q, unsigned ch, bool rec)
{
    struct ua_plugin_instance start=route_reads(q,ch,rec,false);
    unsigned sent=nbells, c=dev.dsp[1].cmd.write_ptr;
    dev.mixer_rb_data[0]^=BIT(6*ch);
    assert(SEND(start)==-EBUSY && sent==nbells);
    dev.mixer_rb_data[0]^=BIT(6*ch);
    assert(!SEND(start));
    assert(slots[2][c][1]==q.reserved[0] && slots[2][c+1][1]==q.reserved[0]);
    route_reads(q,ch,rec,true);
    check_mode(ch,rec ? "rec" : "mon");
    assert(!input_busy(ch,true) && input_busy(ch,false));
    /* A confirmed relay changes only this strip's source. No additional
     * DSP command, handle, sequence or recording tap is needed. */
    sent=nbells;
    mutex_lock(&dev.lock);
    struct ua_plugin_inst *owner=ua_mkii_input_owner(&host,ch);
    int from=ua_mkii_input_source(&dev,ch,false), to=3-from;
    u32 sequence=owner->mkii_sequence;
    assert(from && ua_mkii_input_binding(&host,ch)==from);
    assert(ua_mkii_rebind_input(&host,ch,from,to)==-EIO);
    dev.mkii_monitor.source_busy=true;
    assert(ua_mkii_rebind_input(&host,ch,to,from)==-EIO);
    assert(ua_mkii_rebind_input(&host,ch,from,from)==-EIO);
    dev.mixer_rb_data[0]^=BIT(6*ch);
    assert(ua_mkii_input_binding(&host,ch)==from && ua_mkii_input_busy(&host,ch,true));
    assert(!ua_mkii_rebind_input(&host,ch,from,to));
    dev.mkii_monitor.source_busy=false;
    assert(!ua_mkii_input_busy(&host,ch,true) && ua_mkii_input_binding(&host,ch)==to);
    assert(!strcmp(ua_mkii_input_mode(&host,ch),rec ? "rec" : "mon"));
    dev.mixer_rb_data[0]^=BIT(6*ch);
    dev.mkii_monitor.source_busy=true;
    assert(!ua_mkii_rebind_input(&host,ch,to,from));
    dev.mkii_monitor.source_busy=false;
    assert(nbells==sent && owner==ua_mkii_input_owner(&host,ch) && owner->mkii_sequence==sequence);
    mutex_unlock(&dev.lock);
    /* Direct-on remains bound to the admitted source after all route reads.
     * A source change must never prevent clearing an already enabled send. */
    sent=nbells;
    dev.mixer_rb_data[0]^=BIT(6*ch);
    assert(ua_mkii_direct_change(&dev,ch,true,1,++dev.mixer_rb_generation)<0);
    dev.mixer_rb_data[0]^=BIT(6*ch);
    if (!ch) {
        dev.mixer_rb_data[0]|=BIT(24);
        assert(ua_mkii_direct_change(&dev,ch,true,1,++dev.mixer_rb_generation)<0);
        dev.mixer_rb_data[0]&=~BIT(24);
    }
    assert(nbells==sent && !dev.mkii_monitor.invalid && !host.mkii_failed);
    direct(ch,true);
    sent=nbells;
    assert(destroy(&file_a,q.handle)==-EADDRINUSE && nbells==sent);
    dev.mixer_rb_data[0]^=BIT(6*ch);
    direct(ch,false);
    dev.mixer_rb_data[0]^=BIT(6*ch);
}
static void stop_pcm(struct snd_pcm_substream *rec, struct snd_pcm_substream *play)
{
    unsigned instances=host.n_instances, sent=nbells, puts=nputs;
    dev.audio.mkii_stops++;
    dev.audio.running_subs=2;
    assert(!ua_pcm_close(rec) && !caps());
    assert(host.n_instances==instances && nbells==sent && nputs==puts);
    dev.audio.running_subs=ax_control=0;
    assert(!ua_pcm_close(play) && !dev.audio.transport_running && !dev.mkii_pcm_open);
}
static void stop_strips(void)
{
    mutex_lock(&host.mutex);
    mutex_lock(&dev.lock);
    assert(!ua_strips_stop_mkii(&dev));
    mutex_unlock(&dev.lock);
    assert(!ua_plugin_fence_wait(&dev,1));
    mutex_unlock(&host.mutex);
    check_gains(0);
}
static void finish(void)
{
    mutex_lock(&dev.lock);
    ua_strips_free(&dev);
    mutex_unlock(&dev.lock);
    cleanup();
    assert(!k_objects && !dma_live && !sleeps_locked);
}
'''


def test_physical_inserts(monkeypatch):
    live.swap.run(input_source(monkeypatch) + INPUT_HELPERS + r'''
static void run(unsigned ch)
{
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play={&dev,0,runtime}, rec={&dev,1,runtime+1};
    direct_session(4,&rec,&play);
    bq_table[2054-0x800]=bq_table[2075-0x800]=0x81000000;
    struct ua_plugin_instance a=physical(ch,true), b=physical(ch^1,false), bad=a;
    assert(SEND(a)==-EPERM);
    host.mkii_live_inputs=true;
    bad.reserved[0]=0x00200002;
    assert(SEND(bad)==-EPERM);
    bad.reserved[0]=0x00200018;
    assert(SEND(bad)==-EPERM);
    phys_rec[ARRAY_SIZE(phys_rec)-1]=0;
    assert(SEND(a)==-EPERM);
    phys_rec[ARRAY_SIZE(phys_rec)-1]=4;
    dev.mixer_rb_data[0]|=BIT(2);
    assert(SEND(a)==-EADDRINUSE);
    dev.mixer_rb_data[0]&=~BIT(2);
    dev.audio.preamp[ch].custom=true;
    assert(SEND(a)==-EADDRINUSE);
    dev.audio.preamp[ch].custom=false;
    direct(ch,true);
    assert(SEND(a)==-EADDRINUSE);
    direct(ch,false);
    assert(!host.board_queries);
    direct(ch^1,true);
    assert(!SEND(a));
    assert(!input_busy(ch^1,false));
    check_route(a,ch,true);
    direct(ch^1,false);
    bad=physical(ch,false);
    assert(SEND(bad)==-EBUSY);
    assert(!SEND(b));
    check_route(b,ch^1,false);
    struct ua_plugin_instance v=lane_stage(0,2075);
    assert(!SEND(v));
    confirm(&v);
    struct ua_plugin_instance w=lane_stage(1,2075);
    assert(!SEND(w));
    confirm(&w);
    assert(caps()==12 && host.n_instances==4);
    assert(!destroy(&file_a,a.handle) && !input_busy(ch,false));
    check_mode(ch,"none");
    check_mode(ch^1,"mon");
    assert(input_busy(ch^1,false) && caps()==15);
    check_tap(&v);
    check_tap(&w);
    assert(!destroy(&file_a,w.handle) && !destroy(&file_a,b.handle));
    assert(!host.dsp[1].releases && !destroy(&file_a,v.handle));
    assert(host.dsp[1].releases==2 && !host.n_instances && !host.mkii_failed);
    stop_pcm(&rec,&play);
    ua_plugin_file_release(&file_a);
    stop_strips();
    finish();
}
int main(void)
{
    run(0);
    run(1);
    return 0;
}
''')


def test_physical_start_source_changed_before_publication(monkeypatch):
    live.swap.run(input_source(monkeypatch) + INPUT_HELPERS + r'''
static u32 toggle;
static void change_source_on_retry(void)
{
    /* The first submit failed after the staged check. The mixer can publish
     * a new readback while ua_xact_publish sleeps outside ua->lock. */
    assert(host.mutex.held && host.mkii_writing && !dev.lock.held);
    assert(!timer_locked && !dma_locked && nputs==fail_put_at+1);
    dev.mixer_rb_data[0]^=toggle;
    dev.mixer_rb_generation++;
    fail_put_at=~0u;
    on_tick=NULL;
}
static void run(unsigned ch, u32 change)
{
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play={&dev,0,runtime}, rec={&dev,1,runtime+1};
    direct_session(4,&rec,&play);
    host.mkii_live_inputs=true;
    bq_table[2054-0x800]=bq_table[2075-0x800]=0x81000000;
    struct ua_plugin_instance v=lane_stage(0,2075);
    assert(!SEND(v));
    confirm(&v);
    direct(ch^1,true);
    struct ua_pool_usage before[4], after[4];
    assert(!ua_pool_read_usage(host.dsp[1].pools,before));
    struct ua_plugin_instance a=physical(ch,!ch);
    assert(!SEND(a));
    struct ua_plugin_instance start=route_reads(a,ch,!ch,false);
    struct ua_plugin_inst *in=owned(&file_a,&a);
    unsigned sent=nbells, puts=nputs, c=dev.dsp[1].cmd.write_ptr;
    assert(in && in->mkii_taps==15 && !in->started);
    toggle=change;
    fail_put_at=puts+1;
    on_tick=change_source_on_retry;
    assert(SEND(start)==-EBUSY && !on_tick);
    /* All five START words fit on retry. Only the final hold rejected
     * them, and the producer pointer rolled back without a doorbell. */
    assert(nputs==puts+2+5 && nbells==sent && dev.dsp[1].cmd.write_ptr==c);
    assert(!host.mkii_failed && !host.mkii_writing && !host.xact_count);
    assert(!in->started && in->placed && in->mkii_taps==15 && caps()==268);
    assert(!destroy(&file_a,a.handle) && nbells==sent && !host.dsp[1].releases);
    assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(before,after,sizeof(after)));
    assert(host.n_instances==1 && owned(&file_a,&v)->started && caps()==15);
    check_tap(&v);
    check_gains(BIT(ch^1));
    direct(ch^1,false);
    assert(!destroy(&file_a,v.handle) && !host.n_instances && host.dsp[1].releases==2);
    stop_pcm(&rec,&play);
    ua_plugin_file_release(&file_a);
    stop_strips();
    finish();
}
int main(void)
{
    run(0,BIT(0));
    run(1,BIT(6));
    run(0,BIT(24)); /* Hi-Z on input 1 */
    return 0;
}
''')


def test_stopped_physical_retirement(monkeypatch):
    live.swap.run(input_source(monkeypatch) + INPUT_HELPERS + r'''
enum { QUIET, QUIET_ORPHAN, STALE_STRIPS, RESTORE_TIMEOUT,
       DIRECT_ON, DIRECT_ORPHAN, BAD_TAP, READ_TIMEOUT };
static unsigned restores;
static void check_restore_fence(void)
{
    /* The stopped ledger can roll back under host.mutex. Until the ring
     * consumes this fence, nobody can reuse it or retire the next lane. */
    unsigned c=pos[2], i=restores++;
    const unsigned input[]={0,1,24};
    assert(i<3 && host.n_instances==3-i && !dev.lock.held);
    assert(!dev.audio.transport_running && !dev.mkii_pcm_open && !ax_control);
    assert(!mutex_trylock(&host.mutex) && caps()==UA_PLUGIN_OP_DESTROY);
    assert(host.fence[1] && host.xact_count==1 && !dev.mkii_monitor.direct_mask);
    assert(host.fence[1]->state==UA_XACT_PUBLISHED && !host.fence[1]->mkii_transport);
    assert(target[2]-c==(i==2 ? 7u : 5u) && host.dsp[1].releases==(i==2 ? 2u : 0u));
    const struct ua_plugin_inst *in=list_first_entry(&host.instances,struct ua_plugin_inst,node);
    assert(in->strip_generation==plain->gen && in->synch==(0x00200000 | input[i]));
    assert(slots[2][c][0]==UA_INST_CMD_SYNCH && slots[2][c][1]==in->synch && !slots[2][c][2]);
    assert(slots[2][c+1][0]==UA_INST_CMD_SYNCH && slots[2][c+1][1]==in->synch);
    assert(slots[2][c+1][2]==plain->strip[i].header);
    for (unsigned j=2;j<5;j++)
        assert(slots[2][c+j][0]==UA_INST_CMD_INPUT && slots[2][c+j][1]==input[i]);
    if (i==2) {
        assert(slots[2][c+5][0]==UA_CMD_RELEASE_CODE && slots[2][c+6][0]==UA_CMD_RELEASE_DATA);
        on_tick=NULL;
    }
}
static void fail_route_read(struct ua_plugin_instance a, bool timeout)
{
    u32 value=123;
    struct ua_plugin_instance read={
        .struct_size=sizeof(a), .op=UA_PLUGIN_INST_SERVICE, .handle=a.handle, .epoch=a.epoch,
        .reserved={0x0a000004,0,0,0,1}, .privates=(uintptr_t)&value
    };
    unsigned sent=nbells;
    observed=0; /* REC expects 4 at the effect tap. */
    stalled=timeout;
    assert(SEND(read)==(timeout ? -ETIMEDOUT : -EPROTO));
    assert(nbells==sent+2 && value==123 && host.mkii_failed && !caps());
    assert(host.dsp[1].quarantined==timeout && host.dsp[1].timeouts==timeout);
    assert(host.xact_count==timeout);
    if (timeout) {
        /* Even a late reply cannot turn an unknown read into a receipt. */
        stalled=false;
        fpga_tick();
    }
    assert(destroy(&file_a,a.handle)==-EBUSY && nbells==sent+2);
}
static void run(int fault)
{
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play={&dev,0,runtime}, rec={&dev,1,runtime+1};
    struct ua_pool_usage baseline[4], held[4], after[4];
    bool orphan=fault==QUIET_ORPHAN || fault==DIRECT_ORPHAN;
    bool audible=fault>=DIRECT_ON;
    direct_session(4,&rec,&play);
    host.mkii_live_inputs=true;
    bq_table[2054-0x800]=bq_table[2075-0x800]=0x81000000;
    assert(!ua_pool_read_usage(host.dsp[1].pools,baseline));
    struct ua_plugin_instance a=physical(0,true), b=physical(1,false), v=lane_stage(0,2075);
    /* In this order even a Virtual restore would precede the audible owner. */
    if (fault==DIRECT_ORPHAN) {
        assert(!SEND(v));
        confirm(&v);
    }
    assert(!SEND(a));
    check_route(a,0,true);
    assert(!SEND(b));
    check_route(b,1,false);
    if (fault!=DIRECT_ORPHAN) {
        assert(!SEND(v));
        confirm(&v);
    }
    check_tap(&v);
    direct(0,true);
    direct(1,true);
    if (!audible || fault==DIRECT_ORPHAN)
        direct(0,false);
    if (!audible)
        direct(1,false);
    unsigned mask=fault==DIRECT_ORPHAN ? 2 : (audible ? 3 : 0);
    assert(host.n_instances==3 && !host.dsp[1].releases && dev.mkii_monitor.direct_mask==mask);
    assert(!ua_pool_read_usage(host.dsp[1].pools,held));
    k_log_reset();
    if (fault==BAD_TAP || fault==READ_TIMEOUT)
        fail_route_read(a,fault==READ_TIMEOUT);
    unsigned sent=nbells, puts=nputs;
    if (orphan) {
        ua_plugin_file_release(&file_a);
        assert(dev.audio.running_subs==3 && dev.audio.transport_running);
        assert(!caps() && host.mkii_failed && host.n_instances==3);
        struct ua_plugin_inst *in;
        list_for_each_entry(in,&host.instances,node)
            assert(!in->owner && in->placed && in->started);
    }
    if (host.mkii_failed) {
        check_mode(0,"unknown");
        check_mode(1,"unknown");
        if (audible)
            assert(ua_mkii_direct_change(&dev,1,false,1,++dev.mixer_rb_generation)<0);
    }
    assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(held,after,sizeof(held)));
    assert(nbells==sent && nputs==puts && !host.dsp[1].releases);
    check_gains(mask);

    restores=0;
    if (fault==STALE_STRIPS)
        plain->gen++;
    if (fault==RESTORE_TIMEOUT)
        stalled=true;
    if (fault==QUIET || fault==QUIET_ORPHAN)
        on_tick=check_restore_fence;
    stop_pcm(&rec,&play);
    if (!orphan) {
        assert(host.n_instances==3 && caps()==UA_PLUGIN_OP_DESTROY);
        assert(nbells==sent && !host.dsp[1].releases);
        ua_plugin_file_release(&file_a);
    }
    assert(!host.n_instances && list_empty(&host.instances) && !host.fence[1]);
    assert(!caps() && ua_pcm_open(&play)==-EBUSY);
    if (fault==QUIET || fault==QUIET_ORPHAN) {
        assert(!on_tick && restores==3 && nbells==sent+3 && !host.xact_count);
        assert(!host.dsp[1].quarantined && host.dsp[1].releases==2);
        assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(baseline,after,sizeof(after)));
        assert(K_HAS("teardown consumed: 0 stops, 2 releases"));
        check_gains(0);
        stop_strips();
        assert(host.dsp[1].stops==6 && host.dsp[1].releases==7);
    } else {
        /* STOP did not clear a send. No other head, even a Virtual peer,
         * may be restored through an audible or unproven DSP. */
        if (fault==RESTORE_TIMEOUT) {
            assert(K_HAS("teardown unproven") && pos[2]!=target[2]);
            sent++;
            puts+=5;
            stalled=false;
            fpga_tick();
        }
        assert(host.mkii_failed && host.dsp[1].quarantined && !host.dsp[1].releases);
        assert(!K_HAS("teardown consumed") && !K_HAS("retired on DSP input"));
        assert(dev.mkii_monitor.direct_mask==mask);
        check_gains(mask);
        mutex_lock(&host.mutex);
        mutex_lock(&dev.lock);
        assert(!ua_plugin_dsp_admitted(&dev,1) && ua_strips_stop_mkii(&dev)==-EPERM);
        mutex_unlock(&dev.lock);
        mutex_unlock(&host.mutex);
        struct ua_plugin_instance retry=lane_stage(0,2075);
        assert(ua_plugin_ioctl_instance(&dev,&file_b,(unsigned long)&retry)<0);
        assert(!host.n_instances && nputs==puts && nbells==sent);
        dev.shutdown.counter=1;
        ua_plugin_device_lost(&dev,"test physical removal");
        assert(nbells==sent && nputs==puts && !host.dsp[1].owned && !dev.mkii_monitor.direct_mask);
        assert(K_HAS("physical monitoring may still be on")==audible);
        check_gains(mask); /* forgetting the cache did not send zeros */
    }
    finish();
}
int main(void)
{
    for (int fault=QUIET;fault<=READ_TIMEOUT;fault++)
        run(fault);
    return 0;
}
''')


def ln_commands():
    # Synthetic 178-word edit. Use all 32 blocks, including the three
    # coefficient arrays and the two sequence markers, on the Mic strip.
    scalar = (24, *range(29, 42), *range(46, 51), 53, 54, 55, 58, 59)
    blocks = ([(10, i, 1) for i in scalar] + [(13, 0, 5), (14, 0, 30), (15, 0, 18)]
              + [(10, i, 1) for i in (14, 15, 16, 17, 19)])
    data = []
    for row, word, count in blocks:
        data.extend([0x140003 + count, (row << 24) | word, 0, *([0] * count)])
    assert len(data) == 178
    return live.strips.c_words('ln_batch', data).replace('const ', '')


def test_physical_ln_controls(monkeypatch):
    live.swap.run(input_source(monkeypatch) + INPUT_HELPERS + ln_commands() + r'''
static int read_ln(struct ua_plugin_instance q, unsigned row, unsigned word, unsigned n)
{
    u32 out[16]={};
    struct ua_plugin_instance read={
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_SERVICE, .handle=q.handle, .epoch=q.epoch,
        .reserved={(row<<24)|word,0,0,0,n}, .privates=(uintptr_t)out
    };
    assert(n<=ARRAY_SIZE(out));
    observed=0x3f000000;
    int ret=SEND(read);
    if (!ret) {
        struct ua_plugin_inst *in=owned(&file_a,&q);
        assert(service_addr==in->lease[in->n_res+row].base+word);
        for (unsigned i=0;i<n;i++) assert(out[i]==observed);
    }
    return ret;
}
static void observe_ln(struct ua_plugin_instance q)
{
    const unsigned spans[][3]={
        {10,14,4},{10,19,1},{10,24,1},{10,29,13},{10,46,5},{10,53,3},{10,58,2},
        {13,3,2},{14,3,3},{14,7,16},{14,23,7},{15,3,3},{15,7,11}
    };
    for (unsigned i=0;i<ARRAY_SIZE(spans);i++)
        assert(!read_ln(q,spans[i][0],spans[i][1],spans[i][2]));
}
static unsigned during_source_change;
static void race_before_publish(void)
{
    assert(!dev.lock.held && host.mkii_writing && nputs==fail_put_at+1);
    on_tick=NULL;
    fail_put_at=~0u;
    dev.mixer_rb_data[0]^=during_source_change;
    dev.mixer_rb_generation++;
}
static void relock_after_publish(void)
{
    assert(!dev.lock.held && host.mkii_writing && host.xact_count);
    on_tick=NULL;
    dev.audio.clock_lock_changes+=2;
}
static void source_after_publish(void)
{
    assert(!dev.lock.held && host.mkii_writing && host.xact_count);
    on_tick=NULL;
    dev.mixer_rb_data[0]^=during_source_change;
    dev.mixer_rb_generation++;
}
static void controls(unsigned ch, bool record, void (*lost_receipt)(void))
{
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play={&dev,0,runtime}, rec={&dev,1,runtime+1};
    direct_session(4,&rec,&play);
    host.mkii_live_inputs=true;
    bq_table[2054-0x800]=0x81000000;
    struct ua_plugin_instance q=physical(ch,record);
    assert(!SEND(q));
    check_route(q,ch,record);
    struct ua_plugin_inst *in=owned(&file_a,&q);
    assert(in->mkii_sequence==17 && in->mkii_post_taps==15);
    assert(!read_ln(q,10,45,1));
    unsigned sent=nbells;
    assert(read_ln(q,6,45,1)==-EPERM && read_ln(q,10,45,2)==-EPERM);
    assert(read_ln(q,11,0,4)==-EPERM && read_ln(q,12,0,4)==-EPERM && nbells==sent);
    uintptr_t ptr=(uintptr_t)ln_batch;
    struct ua_plugin_instance write={
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_SERVICE, .handle=q.handle, .epoch=q.epoch,
        .reserved={0,ARRAY_SIZE(ln_batch),(u32)ptr,(u64)ptr>>32}
    };
    for (unsigned seq=17;seq<=20;seq+=3) {
        observe_ln(q);
        ln_batch[161]=ln_batch[177]=seq;
        sent=nbells;
        const u32 bad[]={0x06000000,0x0a000004,0x0a00002d,0x0b000000,0x0c000000};
        for (unsigned i=0;i<ARRAY_SIZE(bad);i++) {
            ln_batch[1]=bad[i];
            assert(SEND(write)==-EPERM);
        }
        ln_batch[1]=0x0a000018;
        ln_batch[161]++;
        assert(SEND(write)==-EPERM);
        ln_batch[177]++;
        assert(SEND(write)==-EPERM);
        ln_batch[161]=ln_batch[177]=seq;
        ln_batch[3]=0x7f800000;
        assert(SEND(write)==-EPERM && in->mkii_sequence==seq && nbells==sent);
        ln_batch[3]=0;
        bool monitored=seq==17;
        if (monitored)
            direct(ch,true);
        unsigned calls=direct_calls;
        if (seq==17) {
            unsigned cursor=dev.dsp[1].cmd.write_ptr;
            sent=nbells;
            during_source_change=BIT(6*ch);
            fail_put_at=nputs;
            on_tick=race_before_publish;
            assert(SEND(write)==-EADDRINUSE && !on_tick && nbells==sent);
            assert(in->mkii_sequence==seq && in->mkii_post_taps==15);
            assert(!host.mkii_failed && !host.mkii_writing && !host.xact_count);
            assert(dev.dsp[1].cmd.write_ptr==cursor && input_busy(ch,true));
            dev.mixer_rb_data[0]^=during_source_change;
            dev.mixer_rb_generation++;
            assert(input_busy(ch,true)==monitored);
        }
        if (lost_receipt) {
            /* A source change after publication is as ambiguous as a
             * relock. Neither can be reported as a clean refusal. */
            sent=nbells;
            on_tick=lost_receipt;
            assert(SEND(write)==-ESTALE && !on_tick && nbells>sent);
            assert(host.mkii_failed && !caps() && !in->mkii_post_taps);
            assert(in->mkii_sequence==seq && input_busy(ch,true));
            check_mode(ch,"unknown");
            sent=nbells;
            assert(SEND(write)<0 && read_ln(q,10,4,1)<0 && nbells==sent);
            ua_plugin_file_release(&file_a);
            stop_pcm(&rec,&play);
            dev.shutdown.counter=1;
            ua_plugin_device_lost(&dev,"test unconfirmed physical edit");
            assert(nbells==sent);
            finish();
            return;
        }
        assert(!SEND(write) && in->mkii_sequence==seq+3 && !in->mkii_post_taps);
        assert(direct_calls==calls && dev.mkii_monitor.direct_mask==(monitored?BIT(ch):0));
        observe_ln(q);
        ln_batch[161]=ln_batch[177]=seq+3;
        sent=nbells;
        assert(SEND(write)==-EBUSY && nbells==sent);
        route_reads(q,ch,record,true);
        if (monitored) {
            assert(direct_calls==calls && destroy(&file_a,q.handle)==-EADDRINUSE);
            direct(ch,false);
        }
        assert(in->mkii_post_taps==15 && !input_busy(ch,true));
        check_mode(ch,record ? "rec" : "mon");
        ln_batch[161]=ln_batch[177]=seq;
        assert(SEND(write)==-EPERM && in->mkii_sequence==seq+3);
    }
    assert(!destroy(&file_a,q.handle));
    stop_pcm(&rec,&play);
    stop_strips();
    finish();
}
int main(void)
{
    controls(0,false,NULL);
    controls(1,true,NULL);
    controls(1,true,relock_after_publish);
    controls(0,false,source_after_publish);
    return 0;
}
''')


def test_relay_with_running_input_and_virtual(monkeypatch):
    # Join the actual control waiter and readback observer to the live host.
    # The monitor tests cover the register encoder and hardware mailbox.
    panel = csrc.source('ua_mkii_panel.h')
    monitor = csrc.source('ua_mkii_monitor.h')
    controls = csrc.source('ua_mkii_controls.h')
    source = input_source(monkeypatch) + INPUT_HELPERS + ln_commands()
    source += csrc.between(csrc.source('ua_apollo.h'), '#define UA_PREAMP_GAIN_MIN_DB',
                           '#define UA_PREAMP_PARAM_LINK')
    source += r'''
#define mkii_source_switch true
static const bool mkii_desktop_insert=true;
static const bool mkii_manual_phantom=true;
#define ua_mkii_hp_observe(u) ((void)0)
#define ua_mkii_line_observe(u) ((void)0)
#define msleep(ms) relay_tick(ms)
static void relay_tick(unsigned ms);
'''
    source += csrc.extract(csrc.source('ua_core.c'), 'bool ua_mkii_phantom_profile(')
    source += csrc.between(panel, 'static bool ua_mkii_hp_live(', 'static int ua_mkii_panel_snapshot(')
    source += csrc.extract(panel, 'struct ua_mkii_setting {') + ';\n'
    source += csrc.between(controls, 'enum ua_mkii_control {', 'static int ua_mkii_preamp_field(')
    source += r'''
static struct ua_mkii_setting relay;
static int ua_mkii_control_batch(struct ua_device *u, unsigned id, u32 value,
                                 struct ua_mkii_setting *batch)
{
    assert(u->lock.held && host.mutex.held && (id==UA_MKII_MICLINE1 || id==UA_MKII_MICLINE2));
    u32 mask=BIT(6*(id-UA_MKII_MICLINE1));
    *batch=(struct ua_mkii_setting){0,mask,value ? mask : 0};
    return 1;
}
static int ua_mkii_publish(struct ua_device *u, const struct ua_mkii_setting *batch,
                           unsigned count, u64 expires, bool *published)
{
    assert(u->lock.held && !host.mutex.held && count==1 && expires==1);
    relay=*batch;
    *published=true;
    return 0;
}
''' + '\n'.join(csrc.extract(monitor, sig + '(') for sig in (
        'static bool ua_mkii_edit_ready', 'static bool ua_mkii_link_editable',
        'static bool ua_mkii_phantom_ready', 'static bool ua_mkii_input_ready', 'static u32 ua_mkii_transition_bit',
        'void ua_mkii_monitor_readback', 'static int ua_mkii_monitor_change'))
    live.swap.run(source + csrc.extract(controls, 'static int ua_mkii_control_request(') + r'''
static struct ua_plugin_instance q, v, edit, peer;
static unsigned ch, ticks;
static void sample_panel(void)
{
    mutex_lock(&dev.lock);
    dev.mixer_rb_generation++;
    ua_mkii_monitor_readback(&dev,dev.mixer_rb_generation);
    mutex_unlock(&dev.lock);
}
static void relay_tick(unsigned ms)
{
    const struct ua_mkii_monitor_state *s=&dev.mkii_monitor;
    assert(ms==20 && !dev.lock.held && !host.mutex.held && !dma_locked && !timer_locked);
    assert(s->source_busy && s->busy && !s->verified && ticks<4);
    assert(owned(&file_a,&q)->mkii_source==ch+1);
    if (++ticks==2) {
        assert(s->published==1 && relay.mask==BIT(6*ch));
        /* Before the new source is visible, the old binding still matches.
         * Only source_busy prevents a live edit, replacement or retirement. */
        assert(SEND(edit)==-EADDRINUSE && destroy(&file_a,q.handle)==-EADDRINUSE);
        assert(SEND(peer)==(ch ? -EBUSY : -EADDRINUSE));
        check_tap(&v);
        panel_seq+=2;
        dev.mixer_rb_data[0]=(dev.mixer_rb_data[0]&~relay.mask)|relay.value;
        dev.mixer_rb_data[3]|=BIT(12+ch);
    } else if (ticks==3) {
        assert(s->preamp_transition && s->moved);
        dev.mixer_rb_data[3]&=~BIT(12+ch);
    }
    sample_panel();
}
static void run(void)
{
    struct snd_pcm_runtime runtime[2]={};
    struct snd_pcm_substream play={&dev,0,runtime}, rec={&dev,1,runtime+1};
    direct_session(4,&rec,&play);
    host.mkii_live_inputs=true;
    bq_table[2054-0x800]=bq_table[2075-0x800]=0x81000000;
    dev.mixer_rb_data[2]=BIT(16);
    dev.mixer_rb_data[3]=26 | (26<<6);
    sample_panel();
    v=lane_stage(0,2075);
    assert(!SEND(v));
    confirm(&v);
    mutex_lock(&dev.lock);
    assert(ua_mkii_phantom_ready(&dev,0));
    mutex_unlock(&dev.lock);
    q=physical(ch,!ch);
    assert(!SEND(q) && dev.mkii_monitor.changed==dev.mixer_rb_generation+1);
    check_route(q,ch,!ch);
    /* A Virtual insert alone may coexist with a parked MIC. The
     * physical route on either input excludes a 48V change on both. */
    mutex_lock(&dev.lock);
    assert(!ua_mkii_phantom_ready(&dev,0) && !ua_mkii_phantom_ready(&dev,1));
    mutex_unlock(&dev.lock);
    uintptr_t ptr=(uintptr_t)ln_batch;
    edit=(struct ua_plugin_instance){
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_SERVICE, .handle=q.handle, .epoch=q.epoch,
        .reserved={0,ARRAY_SIZE(ln_batch),(u32)ptr,(u64)ptr>>32}
    };
    ln_batch[161]=ln_batch[177]=17;
    assert(!SEND(edit));
    route_reads(q,ch,!ch,true);
    ln_batch[161]=ln_batch[177]=20;
    /* Race a peer CREATE on MIC -> LINE and a fully staged peer START
     * on LINE -> MIC. Both must fail before touching a DSP ring. */
    peer=physical(ch^1,true);
    if (ch) {
        assert(!SEND(peer));
        peer=route_reads(peer,ch^1,true,false);
    }
    sample_panel();
    struct ua_plugin_inst *owner=owned(&file_a,&q);
    u32 head=owner->lease[owner->n_res].base;
    unsigned sent=nbells, puts=nputs, instances=host.n_instances;
    s64 request[]={UA_MKII_MICLINE1+ch,!ch,dev.mixer_rb_generation,1};
    ticks=panel_seq=0;
    assert(!ua_mkii_control_request(&dev,request));
    assert(ticks==4 && dev.mkii_monitor.verified==1 && !dev.mkii_monitor.source_busy);
    /* Only the Virtual SERVICE descriptor and read reached the rings. */
    assert(nbells==sent+2 && nputs==puts+2 && host.n_instances==instances);
    assert(owned(&file_a,&q)==owner && owner->started && owner->lease[owner->n_res].base==head);
    assert(owner->mkii_source==2-ch && owner->mkii_sequence==20 && owner->mkii_post_taps==15);
    assert(owner->mkii_tap_words[0]==(ch ? 4 : 0) && owner->mkii_tap_words[1]==(ch ? 0 : 4));
    check_mode(ch,ch ? "mon" : "rec");
    check_gains(0);
    assert(!input_busy(ch,true));
    if (ch)
        assert(!destroy(&file_a,peer.handle));
    sample_panel();
    request[1]=ch;
    request[2]=dev.mixer_rb_generation;
    assert(!destroy(&file_a,q.handle) && dev.mkii_monitor.changed==dev.mixer_rb_generation+1);
    assert(ua_mkii_control_request(&dev,request)==-ESTALE && ticks==4);
    assert(!destroy(&file_a,v.handle) && !host.mkii_failed);
    stop_pcm(&rec,&play);
    stop_strips();
    finish();
}
int main(void)
{
    for (ch=0;ch<2;ch++) run();
    return 0;
}
''')
