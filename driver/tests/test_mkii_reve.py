# SPDX-License-Identifier: GPL-2.0-only
"""Isolated Rev E diagnostic. All payloads and responses are synthetic."""
import re

import khost
import csrc
import test_mkii_bx20_stereo as bx
import test_mkii_live_insert as live


def test_reve_diagnostic(monkeypatch):
    # Reuse the 2120 family fixture and frame encoder, with mono routing.
    source = bx.stereo_source(monkeypatch) + bx.PAIR_IO
    monkeypatch.syspath_prepend(str(csrc.DRIVER.parent / "mixer-engine"))
    from fet_table import _MODERN_FRAME, _encode
    words = []
    for seq in (12, 13):
        fixed = {59: seq, 133: seq, 160: 64, 161: 0x3c800000, 157: 3, 51: 1, 61: 0x3f800000}
        for row, offset, count in _MODERN_FRAME:
            words.extend(_encode(row, offset, [fixed.get(offset + j, 0) for j in range(count)]))
    assert len(words) == 500
    source += live.strips.c_words("timing", words).replace("const ", "")
    rows = [[1, 10, 0xffffffff, 0], [1, 30, 6, 0],
            *[[3, 2048, 0x01000000 + k, 2] for k in (14, 15, 6, 7)],
            [1, 430, 8, 0], *[[1, 55, 0x06000000 + k, 0] for k in range(200, 213)]]
    source += 'static struct ua_plugin_private test_rows[] = {' + ','.join(
        '{' + ','.join(map(str, r)) + '}' for r in rows) + '};\n'
    cmd = [0x14000a, 0, 0xa4, 0x40000000, 1, 1, 0x22, 2, 0x83e, 2120,
           0x140007, 0x01000000, 0xc, 0x40000000, 1, 1, 256,
           0x140004, 0x01000010, 0, 145, 0x140006, 0x06000001, 2, 1, 1, 4]
    pin = live.classic.recipe_pin(dict(
        render_id=2120, scratch=[512, 288, 0], private_rows=rows, commands=cmd,
        resources=[live.module(64, 0xf00001, 0x02000000, 3), live.module(60, 0xf00002, 1, 2)]))
    body = khost.body
    profiles, n = re.subn(r'(ua_reve = \{[^}]*\.pin = ")[a-f0-9]{64}', rf'\g<1>{pin}',
                          body('ua_mkii_classic.h'))
    assert n == 1
    profiles = '#define UA_REVE_DIAGNOSTIC 1\n' + profiles
    monkeypatch.setattr(khost, 'body', lambda src: profiles if src == 'ua_mkii_classic.h' else body(src))
    source += live.strips.c_words('mono', cmd).replace('const ', '')
    live.swap.run(source + r'''
int main(void)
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
    struct ua_pool_usage baseline[4], after[4];
    assert(!ua_pool_read_usage(host.dsp[1].pools,baseline));
    assert(!ua_pcm_open(&rec) && !ua_pcm_open(&play));
    dev.audio.transport_gen=1;
    dev.audio.transport_running=dev.audio.period_timer_running=dev.mkii_prepared=true;
    ax_control=UA_AX_CTRL_START;
    dev.audio.running_subs=3;
    dev.mixer_rb_data[2]=12 | (18 << 8);
    assert(!ua_mkii_classic_lookup(8,2120));
    for (unsigned c=6;c<=7;c++) {
        const struct ua_mkii_classic *p=ua_mkii_classic_lookup(c,2120);
        assert(p && ua_classic_read(p,6,153,7,false,false));
        assert(!ua_classic_read(p,6,153,9,false,false));
        assert(ua_classic_read(p,6,153,7,true,true));
        assert(!ua_classic_read(p,6,153,9,true,true));
    }
    q=lane_stage(0,2120);
    uintptr_t ptr=(uintptr_t)mono;
    q.reserved[1]=ARRAY_SIZE(mono);
    q.reserved[2]=(u32)ptr;
    q.reserved[3]=(u64)ptr>>32;
    q.n_private=ARRAY_SIZE(test_rows);
    q.privates=(uintptr_t)test_rows;
    unsigned queries=host.board_queries;
    q.reserved[0]++;
    assert(SEND(q)==-EPERM);
    q.reserved[0]--;
    mono[20]++;
    assert(SEND(q)==-EPERM && host.board_queries==queries);
    mono[20]--;
    bq_table[2120-0x800]=1;
    struct ua_plugin_instance copy=q;
    assert(SEND(copy)==-EACCES && !host.n_instances);
    bq_table[2120-0x800]=bq_table[2075-0x800]=0x81000000;
    struct ua_plugin_instance other=lane_stage(2,2075);
    assert(!SEND(other));
    confirm(&other);
    queries=host.board_queries;
    assert(SEND(q)==-EBUSY && host.board_queries==queries);
    assert(!destroy(&file_a,other.handle));
    assert(!SEND(q) && caps()==12 && host.board_queries==queries+1);
    struct ua_plugin_inst *in=owned(&file_a,&q);
    assert(in && in->mkii_profile==&ua_reve && in->mkii_sequence==12);
    u32 reply[16]={};
    for (int started=0;started<=1;started++) {
        if (started) confirm(&q);
        unsigned sent=nbells;
        assert(read_bx(&q,6,153,reply,7)==-EPERM);
        assert(read_bx(&q,6,153,reply,10)==-EPERM);
        assert(read_bx(&q,6,154,reply,9)==-EPERM);
        assert(nbells==sent && !read_bx(&q,6,153,reply,9));
    }
    other=lane_stage(1,2075);
    assert(SEND(other)==-EBUSY && host.board_queries==queries+1);
    for (unsigned i=0;i<2;i++) {
        unsigned index=i*250+59;
        timing[index]^=1;
        assert(edit_bx(&q,timing,500)==-EPERM);
        timing[index]^=1;
    }
    assert(!edit_bx(&q,timing,500) && in->mkii_sequence==18);
    assert(edit_bx(&q,timing,500)==-EPERM);
    assert(!read_bx(&q,6,153,reply,9));
    assert(!destroy(&file_a,q.handle) && !host.n_instances && caps()==3);
    assert(!ua_pool_read_usage(host.dsp[1].pools,after));
    assert(!memcmp(baseline,after,sizeof(after)));
    assert(host.dsp[1].uploads==host.dsp[1].releases+5);
    assert(read_bx(&q,6,153,reply,9)==-ENOENT);
    dev.audio.mkii_stops++;
    dev.audio.running_subs=2;
    assert(!ua_pcm_close(&rec));
    dev.audio.running_subs=ax_control=0;
    assert(!ua_pcm_close(&play));
    mutex_lock(&host.mutex);
    mutex_lock(&dev.lock);
    assert(!ua_strips_stop_mkii(&dev));
    mutex_unlock(&dev.lock);
    assert(!ua_plugin_fence_wait(&dev,1));
    mutex_unlock(&host.mutex);
    mutex_lock(&dev.lock);
    ua_strips_free(&dev);
    mutex_unlock(&dev.lock);
    cleanup();
    assert(!k_objects && !dma_live && !sleeps_locked);
    return 0;
}
''')
