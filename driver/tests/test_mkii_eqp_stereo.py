# SPDX-License-Identifier: GPL-2.0-only
"""Live EQP stereo on the fake Twin. All resources and commands are synthetic."""

import re

import csrc
import khost
import test_mkii_bx20_stereo as stereo
import test_mkii_live_insert as live


def eqp_source(monkeypatch):
    driver = stereo.stereo_source(monkeypatch)
    rows = [[1, 10, 0xffffffff, 0], [1, 30, 6, 0],
            *[[3, 2048, 0x01000000 + k, 2] for k in (14, 15, 6, 7)],
            [1, 26, 8, 0], [1, 14, 0x06000009, 2], [1, 2, 0x0600000a, 2],
            [2, 2, 0x0600000b, 2], [1, 11, 0x0600000c, 0], [1, 24, 0x0600000d, 2],
            [2, 24, 0x0600000e, 2], [1, 33, 0x0600000f, 0], [1, 130, 0x06000010, 2]]
    cmd = [0x14000a, 0, 0xa4, 0x40000000, 2, 2, 0x22, 2, 0x83e, 2067,
           0x140007, 0x01000000, 0xc, 0x40000000, 2, 2, 256,
           0x140004, 0x01000010, 0, 169, 0x140006, 0x06000001, 2, 2, 2, 4,
           0x140004, 0x06000013, 0, 128, 0x140007, 0x0a000007, 0, 13, 0, 0x3f800000, 13,
           0x140005, 0x0d000007, 0xffffff, 12, 12]
    plan = dict(render_id=2067, scratch=[1096, 192, 0], private_rows=rows, commands=cmd,
                resources=[live.module(64, 0xf00001, 0x02000000, 3),
                           live.module(60, 0xf00002, 1, 2)])
    pin = live.classic.recipe_pin(plan)
    mono = cmd.copy()
    for pos in (4, 5, 14, 15, 24, 25):
        mono[pos] = 1
    mono[30] = 64
    mono_pin = live.classic.recipe_pin(dict(plan, commands=mono,
                                             private_rows=rows[:-1] + [[1, 66, 0x06000010, 2]]))
    body = khost.body
    profiles, n = re.subn(r'(\.id = 2067, .*\.stereo = true,\s*\.pin = ")[0-9a-f]{64}', rf'\g<1>{pin}',
                          body('ua_mkii_classic.h'))
    assert n == 1
    profiles, n = re.subn(r'(2067, 14, ")[0-9a-f]{64}', rf'\g<1>{mono_pin}', profiles)
    assert n == 1
    monkeypatch.setattr(khost, 'body', lambda src: profiles if src == 'ua_mkii_classic.h' else body(src))
    return (driver + stereo.PAIR_IO + live.strips.c_words('eq_cmd', cmd).replace('const ', '') +
            live.strips.c_words('eq_mono', mono) + 'static struct ua_plugin_private eq_rows[] = {' +
            ','.join('{' + ','.join(map(str, r)) + '}' for r in rows) + '};\n')


def test_paired_eqp(monkeypatch):
    assert 'MODULE_INFO(mkii_eqpst, "1");' in csrc.source('ua_core.c')
    live.swap.run(eqp_source(monkeypatch) + r'''
static struct ua_plugin_instance eqp(unsigned first)
{
    uintptr_t p=(uintptr_t)eq_cmd;
    struct ua_plugin_instance q=lane_stage(first,2067);
    q.reserved[0]=((25+first)<<16)|(24+first);
    q.reserved[1]=ARRAY_SIZE(eq_cmd);
    q.reserved[2]=(u32)p;
    q.reserved[3]=(u64)p>>32;
    q.reserved[4]=(192<<16)|1096;
    q.n_private=ARRAY_SIZE(eq_rows);
    q.privates=(uintptr_t)eq_rows;
    return q;
}
static const u32 width[]={2,2}, mono[]={1,1};
static struct ua_plugin_instance prepare_pair(struct ua_plugin_instance *q)
{
    assert(!read_bx(q,0,1,width,2) && !read_bx(q,1,1,width,2) && !read_bx(q,6,1,width,2));
    return checked_start(q);
}
static void start_pair(struct ua_plugin_instance *q)
{
    struct ua_plugin_instance start=prepare_pair(q);
    unsigned c=dev.dsp[1].cmd.write_ptr;
    assert(!SEND(start) && slots[2][c+2][1]==q->reserved[0]);
    assert(slots[2][c+2][2]==owned(&file_a,q)->lease[q->n_resources].base);
}
#define W(r,w,v) 0x140004, ((r)<<24)|(w), 0, v
static void lose_receipt(void)
{
    assert(!dma_locked && !timer_locked && pos[2]!=target[2]);
    dma_busy=true;
    on_tick=NULL;
}
enum scenario { TWO_EQ, WITH_BX, BAD_PRE, BAD_POST, STALE_WITH_PEER };
static void run_eqp(unsigned first,enum scenario fault)
{
    const bool desktop=true;
    char pins[321];
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play = {&dev, 0, runtime}, rec = {&dev, 1, runtime+1};
    struct ua_plugin_instance q={.render_id=2054};
    setup();
    host.mkii_live_insert=true;
    host.mkii_virtual=4;
''' + live.insert.VIRTUAL_SETUP + r'''
    struct ua_pool_usage baseline[4], after[4];
    assert(!ua_pool_read_usage(host.dsp[1].pools,baseline));
    assert(!ua_pcm_open(&rec) && !ua_pcm_open(&play));
    dev.audio.transport_gen=1;
    dev.audio.transport_running=dev.audio.period_timer_running=dev.mkii_prepared=true;
    ax_control=UA_AX_CTRL_START;
    dev.audio.running_subs=3;
    dev.mixer_rb_data[2]=12 | (18 << 8);
    assert(caps()==3 && !ua_mkii_classic_lookup(12,2067));
    q=eqp(first);
    struct ua_plugin_instance bad=q;
    bad.reserved[0]=0x00200018+first;
    assert(SEND(bad)==-EPERM);
    bad=eqp(1);
    assert(SEND(bad)==-EPERM);
    eq_cmd[30]=64;
    assert(SEND(q)==-EPERM);
    eq_cmd[30]=128;
    /* A valid mono recipe with the same board ID cannot claim either pair. */
    bad=q;
    uintptr_t mp=(uintptr_t)eq_mono;
    bad.reserved[2]=(u32)mp;
    bad.reserved[3]=(u64)mp>>32;
    eq_rows[14].dwords=66;
    assert(SEND(bad)==-EPERM && !bad.handle && !host.n_instances);
    eq_rows[14].dwords=130;
    assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(baseline,after,sizeof(after)));
    assert(!host.board_queries);
    bq_table[2067-0x800]=1;
    bad=q;
    assert(SEND(bad)==-EACCES && !bad.handle && !host.n_instances && caps()==3);
    bq_table[2067-0x800]=bq_table[2181-0x800]=0x81000000;
    unsigned sent=0;
    if (fault==STALE_WITH_PEER) {
        /* A host can drop both clients when stereo START fails. Even if
         * the mono client closes first, no more commands can go to DSP 1. */
        struct ua_plugin_instance peer=lane_stage(first^2,2075);
        bq_table[2075-0x800]=0x81000000;
        assert(!SEND(peer));
        confirm(&peer);
        assert(owned(&file_a,&peer)->started);
        assert(!SEND(q) && host.n_instances==2);
        assert(!read_bx(&q,6,19,(u32[]){128,0,0,0},4));
        struct ua_plugin_instance start=prepare_pair(&q);
        sent=nbells;
        on_tick=lose_receipt;
        assert(SEND(start)==-ESTALE && dma_busy && !on_tick);
        dma_busy=false;
        assert(pos[2]==target[2] && host.dsp[1].quarantined && host.mkii_failed && !caps());
        assert(destroy(&file_a,peer.handle)==-EBUSY && destroy(&file_a,q.handle)==-EBUSY);
        ua_plugin_file_release(&file_a);
        assert(host.n_instances==2 && nbells==sent+1);
        goto close;
    }
    assert(!SEND(q) && host.board_queries==2 && caps()==12);
    struct ua_plugin_inst *in=owned(&file_a,&q);
    assert(in && in->mkii_profile->stereo && in->mkii_sequence==14);
    assert(in->lease[in->n_res+14].words==130 && !ua_mkii_pultec_rows(in->rows,in->n_priv,false));
    assert(!ua_classic_read(in->mkii_profile,33,9,5,true,true));
    assert(!read_bx(&q,6,19,(u32[]){128,0,0,0},4));
    if (fault==BAD_PRE) {
        assert(read_bx(&q,1,1,mono,2)==-EPROTO && !in->started);
        goto failed;
    }
    start_pair(&q);
    assert(caps()==15 && in->mkii_taps==127);
    u32 edit[28]={W(13,7,14),0x140014,0x0d000008,0,0,ONE,[24]=W(13,32,14)};
    u32 power[]={W(10,7,14),W(10,8,ONE),W(10,9,0),W(10,10,14)};
    assert(edit_bx(&q,edit,28)==-EPERM);
    assert(!read_bx(&q,0,1,width,2) && edit_bx(&q,edit,28)==-EPERM);
    if (fault==BAD_POST) {
        assert(read_bx(&q,6,1,mono,2)==-EPROTO && in->started);
        goto failed;
    }
    assert(!read_bx(&q,6,1,width,2));
    assert(edit_bx(&q,power,16)==-EPERM && read_bx(&q,14,7,width,2)==-EPERM);
    edit[8]=ONE+1;
    assert(edit_bx(&q,edit,28)==-EPERM);
    edit[8]=ONE;
    assert(!edit_bx(&q,edit,28) && in->mkii_sequence==17 && edit_bx(&q,edit,28)==-EPERM);
    assert(!read_bx(&q,13,32,(u32[]){14},1));
    struct ua_plugin_instance other=fault==TWO_EQ ? eqp(first^2) : pair(first^2);
    assert(!SEND(other) && host.n_instances==2 && caps()==12);
    start_pair(&other);
    assert(caps()==12 && host.board_queries==3);
    /* The synthetic spring's row 13 is too short for an EQ bank. */
    assert(edit_bx(&other,edit,28)==(fault==TWO_EQ ? -EPERM : -EINVAL));
    assert(!read_bx(&other,6,1,width,2) && !read_bx(&other,0,1,width,2));
    assert(edit_bx(&other,edit,28)==(fault==TWO_EQ ? 0 : -EINVAL));
    edit[3]=edit[27]=17;
    assert(!edit_bx(&q,edit,28) && in->mkii_sequence==20);
    /* Crossing the spring's matrix-edit sequences must not switch protocols. */
    for (u32 s=20;s<=29;s+=3) {
        edit[3]=edit[27]=s;
        assert(!edit_bx(&q,edit,28) && in->mkii_sequence==s+3);
    }
    assert(!destroy(&file_a,other.handle) && caps()==15 && !host.dsp[1].releases);
    check_tap(&q);
    unsigned c=dev.dsp[1].cmd.write_ptr;
    assert(!destroy(&file_a,q.handle) && caps()==3 && host.dsp[1].releases==2);
    assert(slots[2][c][1]==q.reserved[0] && !slots[2][c][2]);
    for (unsigned i=0;i<2;i++) {
        assert(slots[2][c+1+4*i][1]==0x00200018+first+i);
        assert(slots[2][c+1+4*i][2]==plain->strip[first+2+i].header);
    }
    goto close;
failed:
    assert(host.mkii_failed && !caps() && in->placed && destroy(&file_a,q.handle)==-EBUSY);
    ua_plugin_file_release(&file_a);
close:
    dev.audio.mkii_stops++;
    dev.audio.running_subs=2;
    assert(!ua_pcm_close(&rec) && !caps());
    dev.audio.running_subs=ax_control=0;
    assert(!ua_pcm_close(&play) && !host.n_instances);
    if (fault==STALE_WITH_PEER) {
        assert(nbells==sent+1 && !host.dsp[1].releases && !host.dsp[1].stops);
        assert(host.dsp[1].quarantined && !caps());
        goto done;
    }
    assert(host.dsp[1].releases==2);
    assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(baseline,after,sizeof(after)));
    mutex_lock(&host.mutex);
    mutex_lock(&dev.lock);
    assert(!ua_strips_stop_mkii(&dev));
    mutex_unlock(&dev.lock);
    assert(!ua_plugin_fence_wait(&dev,1));
    mutex_unlock(&host.mutex);
done:
    mutex_lock(&dev.lock);
    ua_strips_free(&dev);
    mutex_unlock(&dev.lock);
    cleanup();
    assert(!k_objects && !dma_live && !sleeps_locked);
}
int main(void)
{
    for (unsigned first=0;first<=2;first+=2)
        for (int fault=TWO_EQ;fault<=STALE_WITH_PEER;fault++) run_eqp(first,fault);
    return 0;
}
''')
