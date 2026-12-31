# SPDX-License-Identifier: GPL-2.0-only
"""BX 20 diagnostic with synthetic commands and replies on the simulated rings."""
from hashlib import sha256
import json
import re
import runpy

import pytest

import csrc
import khost
import test_mkii_bx20_stereo as bx
import test_mkii_live_insert as live


def test_pinned_stage(monkeypatch):
    # Generate a full-sized fixture without any vendor data. The pages cross
    # both the u8 counter boundary and a complete 1024-entry ring wrap.
    tool = runpy.run_path(str(csrc.DRIVER / 'bx20_pins.py'))
    reads = [
        [0x40000000, 2, 2], [0x22, 2], [2, 2], [2048], [0], [26],
        [0, 0], [0, 0], [0], [0]*16, [0]*16, [0]*5, [36], [2, 2], [2, 2],
        [4], [2181], [0], [1], [2], [3], [0x83e],
    ]
    pages = [['write', [0x140203, 0x2100005e, 0, page, *([0]*511)]] for page in range(tool['PAGES'])]
    pages[0][1].extend([0x1401f5, 0x21001000, 0, *([0]*498)])
    assert len(pages[0][1]) == 1016
    raw = json.dumps([['create'], *pages, *[['read', 0, 0, words] for words in reads], ['start']]).encode()
    pins = tool['pins']
    with pytest.raises(ValueError, match='unapproved'):
        pins(raw)
    monkeypatch.setitem(pins.__globals__, 'STARTUP', sha256(raw).hexdigest())
    rows = pins(raw)
    with pytest.raises(ValueError, match='unapproved'):
        pins(raw + b' ')
    gate = csrc.source('ua_mkii_bx20.h').replace('#include <ua_bx20_pins.inc>', tool['render'](rows))
    gate = re.sub(r'(#define UA_BX20_TABLE_SHA256 ")[a-f0-9]{64}', r'\g<1>' + sha256(b''.join(rows)).hexdigest(), gate)
    # The test mutates the manifest once, before CREATE.
    gate = gate.replace('static const u8 ua_bx20_pins', 'static u8 ua_bx20_pins')
    source = bx.stereo_source(monkeypatch)
    monkeypatch.setattr(live.swap.service, 'READ_FAKE', live.swap.service.READ_FAKE.replace(
        'deliver(d, r, e[2] + 2);', 'if (service_mode != 7) deliver(d, r, e[2] + 2);'))
    body = khost.body
    profiles = '#define UA_BX20_DIAGNOSTIC 1\n' + gate + '\n' + body('ua_mkii_classic.h')
    monkeypatch.setattr(khost, 'body', lambda src: profiles if src == 'ua_mkii_classic.h' else body(src))
    source += 'static u32 replies[][16] = ' + json.dumps(reads).replace('[', '{').replace(']', '}') + ';\n'
    live.swap.run(source + bx.PAIR_IO + r'''
enum fault { OK, CANCEL, STOP, TIMEOUT, READ_STOP, READ_TIMEOUT, WRONG_VALUE, MIX_STOP, MIX_TIMEOUT, BAD_PAN };
static void pan(u32 *data, u32 seq, bool wide)
{
    const u32 half=0x3f000000, offsets[]={1,9,22,23,24,25,26,633954};
    const u32 open[]={ONE,half,0,half, ONE,0,0,ONE};
    const u32 close[]={half,0,half,ONE, half,half,half,half};
    for (unsigned j=0;j<16;j++) {
        unsigned k=j%8;
        data[4*j]=0x140004;
        data[4*j+1]=0x21000000+offsets[k];
        data[4*j+2]=0;
        data[4*j+3]=k<2 || k>=6 ? seq+j/8 : (wide ? open : close)[4*(j/8)+k-2];
    }
}
static void run(enum fault mode)
{
    const bool desktop=true;
    char pins[321];
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play={&dev,0,runtime}, rec={&dev,1,runtime+1};
    struct ua_plugin_instance q={.render_id=2054};
    setup();
    host.mkii_live_insert=true;
    host.mkii_virtual=4;
''' + live.insert.VIRTUAL_SETUP + r'''
    assert(!ua_pcm_open(&rec) && !ua_pcm_open(&play));
    dev.audio.transport_gen=1;
    dev.audio.transport_running=dev.audio.period_timer_running=dev.mkii_prepared=true;
    ax_control=UA_AX_CTRL_START;
    dev.audio.running_subs=3;
    dev.mixer_rb_data[2]=12 | (18 << 8);
    bq_table[2075-0x800]=bq_table[2181-0x800]=0x81000000;
    q=pair(0);
    unsigned queries=host.board_queries;
    /* Even an otherwise valid single-lane mono recipe must fail before
     * board authorization on the stereo diagnostic module. */
    host.mkii_virtual=1;
    struct ua_plugin_instance mono=lane_stage(0,2181);
    cmd[16]=2048;
    assert(SEND(mono)==-EPERM && host.board_queries==queries && !host.n_instances);
    cmd[16]=256;
    host.mkii_virtual=4;
    ua_bx20_pins[1024][31]^=1;
    assert(SEND(q)==-EPERM && host.board_queries==queries);
    ua_bx20_pins[1024][31]^=1;
    struct ua_plugin_instance other=pair(2);
    assert(SEND(other)==-EBUSY && host.board_queries==queries);
    other=lane_stage(2,2075);
    assert(!SEND(other));
    confirm(&other);
    assert(SEND(q)==-EBUSY && !destroy(&file_a,other.handle));
    assert(!SEND(q) && caps()==12);
    struct ua_plugin_inst *in=owned(&file_a,&q);
    struct ua_plugin_instance start={
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_START, .handle=q.handle, .epoch=q.epoch
    };
    u32 page[1016]={0x140203,0x2100005e,[515]=0x1401f5,0x21001000}, width[]={2,2};
    uintptr_t ptr=(uintptr_t)page;
    struct ua_plugin_instance write={
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_SERVICE, .handle=q.handle, .epoch=q.epoch,
        .reserved={0,1016,(u32)ptr,(u64)ptr>>32}
    };
    unsigned before=nbells;
    assert(ua_plugin_ioctl_instance(&dev,&file_b,(unsigned long)&write)==-ENOENT);
    write.epoch++;
    assert(SEND(write)==-ESTALE);
    write.epoch--;
    write.reserved[1]++;
    assert(SEND(write)==-EINVAL);
    write.reserved[1]--;
    u32 out=0;
    write.privates=(uintptr_t)&out;
    write.reserved[4]=1;
    assert(SEND(write)==-EPERM && !out);
    page[1]=0x06000007; /* synthetic linked cell */
    assert(edit_bx(&q,page,1016)==-EINVAL);
    page[1]=0x2100005e;
    assert(nbells==before && !in->mkii_bx_step);
    assert(!in->mkii_bx_step && in->mkii_sequence==37);
    unsigned writes=host.dsp[1].writes;
    unsigned first=dev.dsp[1].cmd.write_ptr;
    for (unsigned i=0;i<UA_BX20_PAGES;i++) {
        unsigned sent=nbells, count=i ? 515 : 1016;
        assert(caps()==12 && SEND(start)==-EPERM);
        assert(read_bx(&q,0,0,replies[0],3)==-EPERM);
        page[3]=i+1;
        assert(edit_bx(&q,page,count)==-EPERM);
        page[3]=i;
        page[514]=1;
        assert(edit_bx(&q,page,count)==-EPERM);
        page[514]=0;
        assert(nbells==sent && in->mkii_bx_step==i && !in->mkii_taps);
        if (i==256 && mode==CANCEL) {
            assert(!destroy(&file_a,q.handle) && !host.n_instances && caps()==3);
            assert_no_routes(first);
            q=pair(0);
            assert(!SEND(q) && !owned(&file_a,&q)->mkii_bx_step);
            assert(edit_bx(&q,page,count)==-EPERM);
            assert(!destroy(&file_a,q.handle));
            goto close;
        }
        if (i==1024 && (mode==STOP || mode==TIMEOUT)) {
            if (mode==STOP) on_tick=stop_in_service;
            else consume_limit=consumed;
            assert(edit_bx(&q,page,count)==(mode==STOP ? -ESTALE : -ETIMEDOUT));
            assert(!in->started && in->mkii_bx_step==i && nbells==sent+1);
            assert(host.mkii_failed && !caps() && host.dsp[1].quarantined);
            assert(host.xact_bytes==(mode==TIMEOUT ? 4096u : 0u));
            assert(destroy(&file_a,q.handle)==-EBUSY);
            consume_limit=~0u;
            fpga_tick();
            locked_reclaim();
            assert(!host.xact_count && host.dsp[1].quarantined && nbells==sent+1);
            goto close;
        }
        assert(!edit_bx(&q,page,count) && !host.xact_count && !host.xact_bytes);
        assert(in->mkii_bx_step==i+1 && in->mkii_sequence==37 && !in->started);
        assert(host.dsp[1].writes==writes+i+2 && nbells==sent+1);
        assert(dev.dsp[1].cmd.write_ptr==((first+i+1)&1023));
    }
    assert(edit_bx(&q,page,515)==-EPERM);
    assert(read_bx(&q,33,94,replies[18],1)==-EPERM);
    for (unsigned i=0;i<ARRAY_SIZE(ua_bx20_reads);i++) {
        u32 row=ua_bx20_reads[i].row, word=ua_bx20_reads[i].word, count=ua_bx20_reads[i].count;
        assert(caps()==12 && SEND(start)==-EPERM);
        assert(read_bx(&q,row,word+1,replies[i],count)==-EPERM);
        if (i==19 && (mode==READ_STOP || mode==READ_TIMEOUT)) {
            unsigned sent=nbells;
            bool lost=mode==READ_TIMEOUT;
            if (lost) service_mode=7;
            else on_tick=stop_in_service;
            assert(read_bx(&q,row,word,replies[i],count)==(lost ? -ETIMEDOUT : -ESTALE));
            assert(!on_tick && pos[2]==target[2] && (pos[3]!=target[3])==lost);
            assert(host.mkii_failed && !caps() && !in->started && in->placed);
            assert(in->mkii_bx_step==UA_BX20_PAGES+i && host.dsp[1].quarantined==lost);
            assert(!host.xact_waiting && host.xact_bytes==(lost ? 4096u : 0u));
            assert(SEND(start)<0 && nbells==sent+2);
            if (lost) {
                reply_on(1,(u32[]){0x80010003,word,replies[i][0]},3);
                locked_reclaim();
                assert(!host.xact_count && host.dsp[1].quarantined && nbells==sent+2);
            }
            goto close;
        }
        if (mode==WRONG_VALUE && i==19) {
            assert(read_bx(&q,row,word,(u32[]){0},count)==-EPROTO);
            assert(host.mkii_failed && !caps() && !in->started && in->mkii_bx_step==UA_BX20_PAGES+i);
            goto close;
        }
        assert(!read_bx(&q,row,word,replies[i],count));
    }
    assert(caps()==268 && !SEND(start) && caps()==15);
    other=lane_stage(2,2075);
    assert(SEND(other)==-EBUSY);
    assert(edit_bx(&q,page,515)==-EPERM && read_bx(&q,33,94,replies[18],1)==-EPERM);
    assert(!read_bx(&q,0,1,width,2) && !read_bx(&q,6,1,width,2));
    u32 edit[32], cut[]={0x140004,0x21000006,0,1}, linked[64];
    for (u32 seq=37;seq<=49;seq+=3) {
        pan(linked,seq,true);
        assert(edit_bx(&q,linked,64)==-EPERM);
        const u32 matrix[]={1,9,10,11,12,13,26,633954};
        const u32 mix[]={1,9,18,20,19,21,26,633954};
        u32 dry=seq==43 ? ONE : seq==49 ? 0 : 0x3f6c0535;
        u32 wet=seq==43 ? 0 : seq==49 ? ONE : 0x3ec64bf8;
        const u32 values[]={seq,seq,dry,dry,wet,wet,seq,seq};
        const u32 stereo[]={seq,seq,ONE,0,0,ONE,seq,seq};
        for (unsigned j=0;j<8;j++) {
            edit[4*j]=0x140004;
            edit[4*j+1]=0x21000000+(seq==37 ? matrix[j] : mix[j]);
            edit[4*j+2]=0;
            edit[4*j+3]=seq==37 ? stereo[j] : values[j];
        }
        /* Reject the opposite flag here. The real SERVICE call below must
         * pass live && !initial_mix (false only at 40 and 43). */
        u32 advance=0;
        bool dry_step=seq==40 || seq==43;
        assert(!ua_mkii_live_write(in->mkii_profile,edit,32,dry_step,seq,&advance));
        assert(dev.audio.transport_running && dev.audio.running_subs==3);
        assert(dev.audio.transport_gen==1 && !dev.audio.mkii_stops);
        assert(!edit_bx(&q,edit,32) && in->mkii_sequence==seq+3);
        assert(edit_bx(&q,edit,32)==-EPERM);
        if (seq==37) assert(!read_bx(&q,33,9,(u32[]){37,ONE,0,0,ONE},5));
        else {
            if (seq==43 && (mode==MIX_STOP || mode==MIX_TIMEOUT)) {
                /* Do not advance to the wet pilot on an unconfirmed dry mix. */
                unsigned sent=nbells;
                bool lost=mode==MIX_TIMEOUT;
                if (lost) service_mode=7;
                else on_tick=stop_in_service;
                assert(read_bx(&q,33,9,&seq,1)==(lost ? -ETIMEDOUT : -ESTALE));
                assert(in->started && in->mkii_sequence==46 && !in->mkii_bx_ack);
                assert(host.mkii_failed && !caps() && !host.xact_waiting);
                assert(host.xact_bytes==(lost ? 4096u : 0u));
                assert(edit_bx(&q,edit,32)<0 && nbells==sent+2);
                if (lost) {
                    reply_on(1,(u32[]){0x80010003,9,seq},3);
                    locked_reclaim();
                    assert(!host.xact_count && host.dsp[1].quarantined && nbells==sent+2);
                }
                goto close;
            }
            assert(!read_bx(&q,33,9,&seq,1));
            assert(!read_bx(&q,33,18,(u32[]){dry,wet,dry,wet},4));
        }
        assert(!read_bx(&q,33,26,&seq,1) && edit_bx(&q,cut,4)==-EPERM);
        pan(linked,seq+3,true);
        assert(edit_bx(&q,linked,64)==-EPERM);
        assert(!read_bx(&q,33,633954,&seq,1));
    }
    u32 advance=0, half=0x3f000000;
    pan(linked,0x7f7fffff,true);
    assert(!ua_classic_write(in->mkii_profile,linked,64,true,0x7f7fffff,&advance));
    for (u32 seq=52;seq<=58;seq+=6) {
        bool wide=seq==52;
        u32 last=seq+1, same=wide ? ONE : half, cross=wide ? 0 : half;
        u32 reply[]={same,cross,cross,same,last};
        pan(linked,seq,!wide);
        assert(edit_bx(&q,linked,64)==-EPERM);
        pan(linked,seq,wide);
        assert(!ua_classic_spring(linked,64,true,seq,&advance,false));
        assert(!ua_classic_spring(linked,64,false,seq,&advance,true));
        assert(!ua_classic_spring(linked,32,true,seq,&advance,true));
        assert(read_bx(&q,33,22,reply,5)==-EPERM);
        for (unsigned j=0;j<64;j++) {
            linked[j]^=1;
            assert(!ua_classic_write(in->mkii_profile,linked,64,true,seq,&advance));
            linked[j]^=1;
        }
        assert(!edit_bx(&q,linked,64) && in->mkii_sequence==seq+6 && in->mkii_bx_pan_pending);
        assert(edit_bx(&q,cut,4)==-EPERM && !read_bx(&q,33,9,&last,1));
        if (mode==BAD_PAN) {
            reply[1]^=1;
            assert(read_bx(&q,33,22,reply,5)==-EPROTO);
            assert(host.mkii_failed && !caps() && in->mkii_bx_pan_pending);
            goto close;
        }
        assert(!read_bx(&q,33,22,reply,5) && edit_bx(&q,cut,4)==-EPERM);
        assert(!read_bx(&q,33,633954,&last,1) && !in->mkii_bx_pan_pending);
        assert(in->mkii_bx_wide==wide && !edit_bx(&q,cut,4));
    }
    assert(!edit_bx(&q,cut,4) && !destroy(&file_a,q.handle));
close:
    ua_plugin_file_release(&file_a);
    dev.audio.mkii_stops++;
    dev.audio.running_subs=2;
    assert(!ua_pcm_close(&rec));
    dev.audio.running_subs=ax_control=0;
    assert(!ua_pcm_close(&play) && !host.n_instances);
    if (!host.dsp[1].quarantined) {
        mutex_lock(&host.mutex);
        mutex_lock(&dev.lock);
        assert(!ua_strips_stop_mkii(&dev));
        mutex_unlock(&dev.lock);
        assert(!ua_plugin_fence_wait(&dev,1));
        mutex_unlock(&host.mutex);
    }
    mutex_lock(&dev.lock);
    ua_strips_free(&dev);
    mutex_unlock(&dev.lock);
    cleanup();
    assert(!k_objects && !dma_live && !sleeps_locked);
}
int main(void)
{
    for (unsigned mode=OK;mode<=BAD_PAN;mode++) run(mode);
    return 0;
}
''')
