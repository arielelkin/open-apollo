# SPDX-License-Identifier: GPL-2.0-only
"""One optical lease per stereo pair, with synthetic modules and startup."""
import re

import pytest

import csrc
import khost
import test_mkii_bx20_stereo as stereo
import test_mkii_live_insert as live


def optical_source(monkeypatch, code, tag):
    rid, delay, scratch = (2130, 144, 1130) if tag else (2075, 200, 448)
    driver = stereo.stereo_source(monkeypatch)
    rows = [[1, 10, 0xffffffff, 0], [1, 30, 6, 0],
            *[[3, 2048, 0x01000000 + k, 2] for k in (14, 15, 6, 7)],
            [1, 95, 8, 0], [2, 146, 0x06000042, 0], [1, 32, 0x06000043, 2],
            [2, 41, 0x06000045, 0], *[[1, 266, 0x06000000 + k, 0] for k in range(71, 75)]]
    cmd = [0x14000a, 0, 0xa4, 0x40000000, 2, 2, 0x22, 2, 0x83e, rid,
           0x140007, 0x01000000, 0xc, 0x40000000, 2, 2, 256,
           0x140004, 0x01000010, 0, delay, 0x140006, 0x06000001, 2, 2, 2, 4]
    pin = live.classic.recipe_pin(dict(render_id=rid, scratch=[scratch, 192, 0],
                                       private_rows=rows, commands=cmd,
                                       resources=[live.module(64, 0xf00001, 0x02000000, 3),
                                                  live.module(60, 0xf00002, 1, 2)]))
    body = khost.body
    pattern = rf'(\.id = {rid}, .*\.stereo = true,\s*\.pin = ")[0-9a-f]{{64}}'
    if tag:
        pattern += rf'(?=",\s*\.peak_tag = {tag:#x})'
    profiles, n = re.subn(pattern, rf'\g<1>{pin}', body('ua_mkii_classic.h'))
    assert n == 1
    monkeypatch.setattr(khost, 'body', lambda src: profiles if src == 'ua_mkii_classic.h' else body(src))
    return (driver + stereo.PAIR_IO +
            f'enum {{ RID={rid}, CODE={code}, TAG={tag}, SCRATCH={scratch} }};\n' +
            live.strips.c_words('optical_cmd', cmd).replace('const ', '') +
            'static struct ua_plugin_private optical_rows[] = {' +
            ','.join('{' + ','.join(map(str, r)) + '}' for r in rows) + '};\n')


@pytest.mark.parametrize("key,code,tag", [
    ("grayst", 42, 0x5f3d6db0), ("silverst", 43, 0x5f935550),
    ("la2st", 44, 0x63a46f37), ("la2ast", 45, 0),
])
def test_paired_optical(monkeypatch, key, code, tag):
    assert f'MODULE_INFO(mkii_{key}, "1");' in csrc.source('ua_core.c')
    live.swap.run(optical_source(monkeypatch, code, tag) + r'''
#define W(w,v) 0x140004, 0x09000000|(w), 0, v
static struct ua_plugin_instance optical(unsigned first)
{
    uintptr_t p=(uintptr_t)optical_cmd;
    struct ua_plugin_instance q=lane_stage(first,RID);
    q.reserved[0]=((25+first)<<16)|(24+first);
    q.reserved[1]=ARRAY_SIZE(optical_cmd);
    q.reserved[2]=(u32)p;
    q.reserved[3]=(u64)p>>32;
    q.reserved[4]=(192<<16)|SCRATCH;
    q.n_private=ARRAY_SIZE(optical_rows);
    q.privates=(uintptr_t)optical_rows;
    return q;
}
int main(void)
{
    const bool desktop=true;
    char pins[321];
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play = {&dev, 0, runtime}, rec = {&dev, 1, runtime+1};
    struct ua_plugin_instance q={.render_id=2054}, lanes[2];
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
    assert(caps()==3 && !ua_mkii_classic_lookup(CODE,RID));
    q=optical(1);
    assert(SEND(q)==-EPERM);
    q=optical(0);
    q.reserved[0]=0x00200018;
    assert(SEND(q)==-EPERM);
    q=optical(0);
    optical_cmd[20]++;
    assert(SEND(q)==-EPERM);
    optical_cmd[20]--;
    assert(!host.board_queries && !host.n_instances);
    for (unsigned i=0;i<2;i++) {
        q=optical(2*i);
        bq_table[RID-0x800]=1;
        assert(SEND(q)==-EACCES && !q.handle && host.n_instances==i);
        bq_table[RID-0x800]=0x81000000;
        q=optical(2*i);
        assert(!SEND(q) && host.board_queries==2*(i+1) && host.n_instances==i+1);
        struct ua_plugin_inst *in=owned(&file_a,&q);
        assert(in && in->mkii_profile->stereo && in->mkii_sequence==(TAG ? 1 : 8));
        assert(ua_mkii_units(in)==2 && in->mkii_profile->peak_tag==TAG);
        const u32 width[]={2,2};
        assert(!read_bx(&q,0,1,width,2) && !read_bx(&q,1,1,width,2) && !read_bx(&q,6,1,width,2));
        struct ua_plugin_instance start=checked_start(&q);
        assert(!SEND(start) && caps()==(i ? 12 : 15) && in->mkii_taps==127);
        u32 gain[]={W(7,1), W(31,ONE), W(40,1)};
        u32 legacy[]={0x140004,0x0600000e,0,8, 0x140004,0x0600000f,0,0,
                      0x140004,0x06000010,0,0, 0x140004,0x06000011,0,0,
                      0x140004,0x06000012,0,ONE, 0x140004,0x06000013,0,8};
        u32 *edit=TAG ? gain : legacy;
        unsigned n=TAG ? ARRAY_SIZE(gain) : ARRAY_SIZE(legacy);
        assert(edit_bx(&q,edit,n)==-EPERM);
        assert(!read_bx(&q,0,1,width,2) && edit_bx(&q,edit,n)==-EPERM);
        assert(!read_bx(&q,6,1,width,2) && !edit_bx(&q,edit,n));
        assert(edit_bx(&q,edit,n)==-EPERM && in->mkii_sequence==(TAG ? 4 : 11));
        if (TAG) {
            assert(!read_bx(&q,9,31,(u32[]){ONE},1) && read_bx(&q,9,31,width,2)==-EPERM);
            u32 peak[43]={W(7,4),W(26,0),W(27,0),W(28,TAG==0x5f935550 ? 0x5f3d6db0 : 0x5f935550),
                          W(32,0),0x140013,0x0900000a,0,[39]=W(40,4)};
            assert(edit_bx(&q,peak,43)==-EPERM); /* Other variant's tag */
            peak[15]=TAG;
            assert(!edit_bx(&q,peak,43) && in->mkii_sequence==7);
            u32 mode[]={W(7,7),0x140005,0x0900001d,0,ONE,0,W(40,7)};
            assert(edit_bx(&q,mode,13)==(CODE==44 ? -EPERM : 0));
        } else {
            gain[3]=gain[11]=11;
            assert(edit_bx(&q,gain,12)==-EPERM);
        }
        lanes[i]=q;
        struct ua_plugin_instance conflict=lane_stage(2*i+1,2075);
        assert(SEND(conflict)==-EBUSY && host.board_queries==2*(i+1));
    }
    assert(!destroy(&file_a,lanes[0].handle) && caps()==15 && !host.dsp[1].releases);
    check_tap(&lanes[1]);
    assert(!destroy(&file_a,lanes[1].handle) && caps()==3 && host.dsp[1].releases==2);
    assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(baseline,after,sizeof(after)));
    dev.audio.mkii_stops++;
    dev.audio.running_subs=2;
    assert(!ua_pcm_close(&rec));
    dev.audio.running_subs=ax_control=0;
    assert(!ua_pcm_close(&play) && !host.n_instances);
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
