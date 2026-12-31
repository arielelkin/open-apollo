# SPDX-License-Identifier: GPL-2.0-only
"""Two aligned Virtual pairs with synthetic resources and fake ring traffic."""
import hashlib
import re
import struct

import csrc
import khost
import test_mkii_bx20_stereo as stereo
import test_mkii_live_insert as live


def paired_source(monkeypatch):
    driver = stereo.stereo_source(monkeypatch)
    body = khost.body
    profiles = body("ua_mkii_classic.h")
    # Keep synthetic link words above the editable 1176 control ranges.
    rows = [[1, 10, 0xffffffff, 0], [1, 30, 6, 0],
            *[[3, 2048, 0x01000000 + k, 2] for k in (14, 15, 6, 7)],
            [1, 430, 8, 0], *[[1, 55, 0x06000000 + k, 0] for k in range(200, 213)]]
    code = driver + stereo.PAIR_IO + 'static struct ua_plugin_private test_rows[] = {' + ','.join(
        '{' + ','.join(map(str, r)) + '}' for r in rows) + '};\n'
    ln_rows = rows[:6] + [
        [1, 66, 8, 0], [2, 4, 0x06000014, 2], [1, 4, 0x06000015, 2],
        [1, 5, 0x0600003c, 0], [1, 30, 0x06000040, 0], [1, 18, 0x06000041, 0]]
    code += 'static struct ua_plugin_private ln_rows[] = {' + ','.join(
        '{' + ','.join(map(str, r)) + '}' for r in ln_rows) + '};\n'
    # Give the two 2120 test recipes distinct bodies under the same board ID.
    pins = {}
    for index, (rid, delay) in enumerate(((2070, 200), (2120, 145), (2120, 145), (2121, 200), (2204, 178),
                                          (2054, 200), (2080, 200), (2153, 200), (2190, 145),
                                          (2076, 169), (2077, 169), (2066, 200), (2064, 200),
                                          (2169, 156), (2226, 200), (2122, 145),
                                          (2091, 145), (2091, 200), (2222, 145))):
        cmd = [0x14000a, 0, 0xa4, 0x40000000, 2, 2, 0x22, 2, 0x83e, rid,
               0x140007, 0x01000000, 0xc, 0x40000000, 2, 2, 256,
               0x140004, 0x01000010, 0, delay,
               0x140007, 0x06000001, 2, 2, 2, 4, index]
        pins.setdefault(str(rid), []).append(live.classic.recipe_pin(dict(
            render_id=rid, scratch=[512, 288, 0], private_rows=ln_rows if rid == 2054 else rows, commands=cmd,
            resources=[live.module(64, 0xf00001, 0x02000000, 3), live.module(60, 0xf00002, 1, 2)])))
        code += live.strips.c_words(f"recipe{index}", cmd).replace("const ", "")
    titles = "|".join(pins)
    pattern = rf'(\.id = ({titles}), .*\.stereo = true,\s*\.pin = ")[0-9a-f]{{64}}'
    profiles, n = re.subn(pattern, lambda match: match[1] + pins[match[2]].pop(0), profiles)
    assert n == 19
    # Compare Envolution's locked envelope words to synthetic zeros.
    profiles = profiles.replace("c78d4628e9bc854028dd60de0a59dc119594d029d025bec58883c79aef36e8ce",
                                hashlib.sha256(bytes(8 * 4)).hexdigest())
    monkeypatch.setattr(khost, "body", lambda src: profiles if src == "ua_mkii_classic.h" else body(src))

    # Check that the actual table encoder's ordered frame fits the kernel
    # validator. Keep all synthetic coefficients at zero except fixed words.
    monkeypatch.syspath_prepend(str(csrc.DRIVER.parent / "mixer-engine"))
    from fet_table import _MODERN_FRAME, _encode
    from legacy_1176_table import _BLOCKS, _READS
    frame = [word for r, o, n in _BLOCKS for word in _encode(r, o, [0] * n)]
    assert len(frame) == 178
    code += live.strips.c_words("ln_frame", frame).replace("const ", "")
    code += 'static const struct ua_1176_span ln_reads[] = {' + ','.join(
        '{' + ','.join(map(str, span)) + '}' for span in _READS) + '};\n'
    words = []
    for seq in (12, 13):
        fixed = {59: seq, 133: seq, 160: 64, 161: 0x3c800000, 157: 3, 51: 1, 61: 0x3f800000}
        for row, offset, count in _MODERN_FRAME:
            words.extend(_encode(row, offset, [fixed.get(offset + j, 0) for j in range(count)]))
    assert len(words) == 500
    code += live.strips.c_words("timing", words).replace("const ", "")
    from grid_table import layout_for

    def grid_frame(key, group, ones, size, *, advance=0, name=None):
        words = []
        layout = layout_for(key)
        for row, offset, count in layout.groups[group].writes:
            data = ([layout.first + advance - count] if count <= 0 else
                    [0x3f800000 if offset + i in ones else 0 for i in range(count)])
            words.extend(_encode(row, offset, data))
        assert len(words) == size
        return live.strips.c_words(name or key, words).replace("const ", "")

    code += grid_frame("inflator", 0, (10, 11), 40)
    code += grid_frame("envolution", 0, (8, 9), 140)
    code += grid_frame("maag", 5, (35,), 12)
    code += grid_frame("helios", 0, (), 50)
    code += grid_frame("pultecpro", 0, (29,), 31)
    code += grid_frame("pultecprost", 0, (), 28)
    code += grid_frame("pultecprost", 1, (), 31, advance=3, name="stereo_meq")
    code += grid_frame("realverbst", 0, (), 45)
    code += grid_frame("realverbst", 1, (), 62, advance=9, name="diffusion")
    code += grid_frame("realverbst", 2, (), 41, advance=15, name="rv_eq")
    code += grid_frame("cs1st", 0, (120,), 23)
    code += grid_frame("moogst", 2, (8, 9, 11, 16), 64)
    code += grid_frame("moogsest", 1, (8, 9, 11, 16), 68, advance=6)
    code += grid_frame("moogxlst", 14, (), 16)
    return code


def test_paired_inserts(monkeypatch):
    for key in ("1176sest", "revast", "aest", "inflatorst", "envolutionst", "lnst", "neve88legst", "maagst",
                "neve88st", "pultecprost", "heliosst", "realverbst", "cs1st",
                "rawst", "subsynthst", "ua610bst", "moogst", "moogsest", "moogxlst"):
        assert f'MODULE_INFO(mkii_{key}, "1");' in csrc.source("ua_core.c")
    live.swap.run(paired_source(monkeypatch) + r'''
#define W(w,v) 0x140004, 0x06000000|(w), 0, v
static u32 gain[]={W(54,1),W(55,1),W(52,3),W(12,14),W(13,1),W(14,1),W(15,0),W(17,14)};
static u32 eq[]={W(14,130),0x14000b,0x0600002b,0,0,0,0,0,0,0,0,0,
                 0x14000b,0x06000033,0,0,0,0,0,0,0,0,0,W(75,130)};
static u32 gate[]={0x140004,0x13000007,0,64,0x14000b,0x13000014,0,0,0,0,0,0,0,0,0,
                   0x140004,0x1300001c,0,64};
#define R(r,w,v) 0x140004, ((r)<<24)|(w), 0, v
static u32 raw_gain[]={R(14,7,14),R(14,8,0),R(14,10,14),R(17,7,15),R(17,8,0),R(17,10,15)};
static u32 solo[]={0x140007,0x0d00000b,0,0,0,0,ONE};
static u32 tube[]={R(10,7,68),R(10,10,0x409665a5),R(10,8,0),R(10,9,0),R(10,20,68)};
struct test_recipe {
    u32 *cmd, *edit;
    unsigned words, code, initial, next, fixed;
};
static const struct test_recipe recipes[]={
    {recipe0, gain, ARRAY_SIZE(gain), 46, 14, 17, 11},
    {recipe1, timing, ARRAY_SIZE(timing), 47, 12, 18, 115},
    {recipe2, timing, ARRAY_SIZE(timing), 48, 12, 18, 115},
    {recipe3, inflator, ARRAY_SIZE(inflator), 50, 2, 5, 35},
    {recipe4, envolution, ARRAY_SIZE(envolution), 51, 2, 5, 71},
    {recipe5, ln_frame, ARRAY_SIZE(ln_frame), 49, 17, 20, 161},
    {recipe6, eq, ARRAY_SIZE(eq), 52, 130, 133, 7},
    {recipe7, maag, ARRAY_SIZE(maag), 54, 1, 1, 7},
    {recipe8, gate, ARRAY_SIZE(gate), 53, 64, 67, 18},
    {recipe9, pultecprost, ARRAY_SIZE(pultecprost), 55, 42, 45, 7},
    {recipe10, helios, ARRAY_SIZE(helios), 56, 24, 30, 41},
    {recipe11, realverbst, ARRAY_SIZE(realverbst), 57, 397, 406, 23},
    {recipe12, cs1st, ARRAY_SIZE(cs1st), 58, 28, 31, 14},
    {recipe13, raw_gain, ARRAY_SIZE(raw_gain), 59, 6, 6, 7},
    {recipe14, solo, ARRAY_SIZE(solo), 60, 1, 1, 3},
    {recipe15, tube, ARRAY_SIZE(tube), 61, 68, 71, 7},
    {recipe16, moogst, ARRAY_SIZE(moogst), 62, 25, 31, 23},
    {recipe17, moogst, ARRAY_SIZE(moogst), 63, 25, 31, 23},
    {recipe18, moogxlst, ARRAY_SIZE(moogxlst), 64, 1, 1, 3},
};
static struct ua_plugin_instance request(const struct test_recipe *profile, unsigned first)
{
    uintptr_t p=(uintptr_t)profile->cmd;
    struct ua_plugin_instance q=lane_stage(first,profile->cmd[9]);
    q.reserved[0]=((25+first)<<16)|(24+first);
    q.reserved[1]=ARRAY_SIZE(recipe0);
    q.reserved[2]=(u32)p;
    q.reserved[3]=(u64)p>>32;
    q.n_private=q.render_id==2054 ? ARRAY_SIZE(ln_rows) : ARRAY_SIZE(test_rows);
    q.privates=(uintptr_t)(q.render_id==2054 ? ln_rows : test_rows);
    return q;
}
static void ln_observations(struct ua_plugin_instance *q,u32 seq)
{
    u32 reply[16]={};
    for (unsigned j=0;j<ARRAY_SIZE(ln_reads);j++) {
        const struct ua_1176_span *span=ln_reads+j;
        reply[0]=j<2 ? seq : 0;
        assert(!read_bx(q,span->row,span->word,reply,span->count));
    }
    assert(read_bx(q,6,45,reply,1)==-EPERM && read_bx(q,6,29,reply,16)==-EPERM);
}
static void run(const struct test_recipe *profile)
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
    q=request(profile,1);
    assert(!ua_mkii_classic_lookup(profile->code,q.render_id) && SEND(q)==-EPERM);
    q=request(profile,0);
    q.reserved[0]=0x00200018;
    assert(SEND(q)==-EPERM);
    q=request(profile,0);
    profile->cmd[27]^=8;
    assert(SEND(q)==-EPERM);
    profile->cmd[27]^=8;
    assert(!host.board_queries && !host.n_instances);
    for (unsigned i=0;i<2;i++) {
        q=request(profile,2*i);
        bq_table[q.render_id-0x800]=1;
        assert(SEND(q)==-EACCES && !q.handle && host.n_instances==i);
        bq_table[q.render_id-0x800]=0x81000000;
        q=request(profile,2*i);
        assert(!SEND(q) && host.board_queries==2*(i+1) && host.n_instances==i+1);
        struct ua_plugin_inst *in=owned(&file_a,&q);
        assert(in && in->mkii_profile->stereo && ua_mkii_units(in)==2);
        assert(in->mkii_sequence==profile->initial);
        /* Check the delay independently of the complete CREATE pin. */
        u32 taps[2];
        assert(ua_mkii_insert_recipe(in->rows,in->n_priv,profile->cmd,q.reserved[1],
                                     &host,in->mkii_profile,taps));
        profile->cmd[20]--;
        assert(!ua_mkii_insert_recipe(in->rows,in->n_priv,profile->cmd,q.reserved[1],
                                      &host,in->mkii_profile,taps));
        profile->cmd[20]++;
        if (q.render_id==2091) {
            /* The same board ID has two delays. The CREATE digest selects SE. */
            assert(in->mkii_profile->moog_se==(profile->code==63));
            struct ua_mkii_classic other=*in->mkii_profile;
            other.moog_se=!other.moog_se;
            assert(!ua_mkii_insert_recipe(in->rows,in->n_priv,profile->cmd,q.reserved[1],
                                          &host,&other,taps));
        }
        const u32 width[]={2,2}, wrong_width[]={2,1};
        assert(!ua_mkii_pair_observe(in,1,1,2,wrong_width) && !in->started);
        assert(!read_bx(&q,0,1,width,2) && !read_bx(&q,1,1,width,2) && !read_bx(&q,6,1,width,2));
        bool ln=q.render_id==2054;
        if (ln) {
            const u32 reply[16]={};
            assert(!read_bx(&q,6,29,reply,16) && !read_bx(&q,6,45,reply,11));
            assert(read_bx(&q,6,29,reply,13)==-EPERM);
        }
        struct ua_plugin_instance start=checked_start(&q);
        assert(!SEND(start) && caps()==(i ? 12 : 15) && in->mkii_taps==127);
        u32 *data=profile->edit;
        unsigned n=profile->words;
        if (ln) ln_frame[161]=ln_frame[177]=17;
        assert(edit_bx(&q,data,n)==-EPERM);
        assert(!read_bx(&q,0,1,width,2) && edit_bx(&q,data,n)==-EPERM);
        assert(!ua_mkii_pair_observe(in,6,1,2,wrong_width) && edit_bx(&q,data,n)==-EPERM);
        assert(!read_bx(&q,6,1,width,2));
        if (data==pultecprost) {
            /* The stereo EQP bank starts three words later. */
            struct ua_mkii_classic mono={.id=2076};
            u32 advance=0;
            assert(ua_grid_eq(&mono,pultecpro,ARRAY_SIZE(pultecpro),42,&advance));
            assert(!ua_grid_eq(&mono,data,n,42,&advance));
            assert(edit_bx(&q,pultecpro,ARRAY_SIZE(pultecpro))==-EPERM);
        }
        if (data==realverbst) {
            /* The upper stereo gains are out of range for mono. */
            struct ua_mkii_classic mono={.id=2066};
            u32 advance;
            data[22]=data[25]=0x3eb3c46c;
            data[37]=data[40]=ONE;
            assert(!ua_classic_write(&mono,data,n,true,397,&advance));
            assert(ua_classic_write(in->mkii_profile,data,n,true,397,&advance) && advance==9);
            data[22]++;
            data[25]++;
            assert(edit_bx(&q,data,n)==-EPERM);
            data[22]--;
            data[25]--;
            data[40]--;
            assert(edit_bx(&q,data,n)==-EPERM);
            data[40]++;
            for (unsigned j=7; j<45; j+=15) {
                for (unsigned k=j+1; k<=j+2; ++k) {
                    data[k]=0x3d800000;
                    assert(edit_bx(&q,data,n)==-EPERM);
                    data[k]=0;
                }
            }
            data[37]=data[40]=ONE+1;
            assert(edit_bx(&q,data,n)==-EPERM);
            data[37]=data[40]=0xbf000000;
            assert(edit_bx(&q,data,n)==-EPERM);
            data[37]=data[40]=ONE;
        }
        if (data==moogst) {
            /* A valid mono frame must not switch a running pair to Mono. */
            struct ua_mkii_classic mono={.id=2091};
            u32 advance;
            assert(!ua_mkii_live_write(&mono,data,n,true,profile->initial,&advance));
            data[23]=ONE;
            assert(ua_mkii_live_write(&mono,data,n,true,profile->initial,&advance) && advance==6);
            assert(edit_bx(&q,data,n)==-EPERM);
            data[23]=0;
        }
        if (data==inflator)
            assert(edit_bx(&q,envolution,ARRAY_SIZE(envolution))==-EPERM);
        if (data==envolution)
            assert(edit_bx(&q,inflator,ARRAY_SIZE(inflator))==-EPERM);
        assert(edit_bx(&q,data,n-4)==(data==solo ? -EINVAL : -EPERM));
        data[n-1]++;
        assert(edit_bx(&q,data,n)==-EPERM);
        data[n-1]--;
        unsigned fixed=profile->fixed;
        data[fixed]^=1;
        assert(edit_bx(&q,data,n)==-EPERM);
        data[fixed]^=1;
        if (ln) {
            ln_observations(&q,16);
            data[1]^=1;
            assert(edit_bx(&q,data,n)==-EPERM);
            data[1]^=1;
            data[3]=0x7f800000;
            assert(edit_bx(&q,data,n)==-EPERM);
            data[3]=0;
            assert(!edit_bx(&q,data,n) && in->mkii_sequence==20);
            ln_observations(&q,17);
            assert(edit_bx(&q,data,n)==-EPERM);
            data[161]=data[177]=20;
            assert(!edit_bx(&q,data,n) && in->mkii_sequence==23);
            ln_observations(&q,20);
        } else {
            assert(!edit_bx(&q,data,n) && in->mkii_sequence==profile->next);
        }
        assert(edit_bx(&q,data,n)==(data==maag || data==solo || data==moogxlst ? 0 : -EPERM));
        assert(read_bx(&q,6,1,width,1)==-EPERM);
        if (data==eq) {
            assert(!read_bx(&q,6,14,width,1));
        } else if (data==gain || data==timing) {
            assert(!read_bx(&q,6,data==timing ? 133 : 17,width,1));
        } else if (data==gate) {
            assert(!read_bx(&q,19,7,width,1) && read_bx(&q,19,7,width,2)==-EPERM);
        } else if (data==moogst) {
            const u32 zeros[12]={};
            u32 resonance[]={W(44,0)};
            assert(!read_bx(&q,7,7,zeros,12) && read_bx(&q,7,7,zeros,11)==-EPERM);
            assert(read_bx(&q,6,59,zeros,1)==-EPERM);
            bool se=profile->code==63;
            assert(edit_bx(&q,resonance,4)==(se ? -EPERM : 0));
            assert(edit_bx(&q,moogsest,68)==(se ? 0 : -EPERM));
            assert(in->mkii_sequence==profile->next+(se ? 6 : 0));
        } else if (data==moogxlst) {
            u32 sum[]={W(83,ONE)};
            const u32 zeros[8]={};
            assert(!read_bx(&q,6,77,zeros,8) && read_bx(&q,6,77,zeros,7)==-EPERM);
            assert(edit_bx(&q,sum,4)==-EPERM);
        } else if (data==maag) {
            const u32 zeros[13]={};
            assert(!read_bx(&q,13,25,zeros,13) && read_bx(&q,13,25,zeros,12)==-EPERM);
            u32 scalar[]={0x140004,0x0d00001e,0,ONE};
            assert(!edit_bx(&q,scalar,4) && in->mkii_sequence==1);
            scalar[3]=0;
            assert(edit_bx(&q,scalar,4)==-EPERM);
        } else if (data==pultecprost || data==helios) {
            const u32 zeros[16]={};
            unsigned len=data==pultecprost ? 5 : 8, other=data==pultecprost ? 8 : 5;
            assert(!read_bx(&q,13,23,zeros,len) && read_bx(&q,13,23,zeros,other)==-EPERM);
            if (data==pultecprost) {
                assert(!read_bx(&q,13,31,zeros,16) && !read_bx(&q,13,47,zeros,1));
                assert(read_bx(&q,13,28,zeros,16)==-EPERM);
                /* The MEQ still uses 31 words, with the sequence advanced by EQP. */
                assert(stereo_meq[3]==45 && stereo_meq[30]==45);
                assert(!edit_bx(&q,stereo_meq,ARRAY_SIZE(stereo_meq)) && in->mkii_sequence==48);
                assert(edit_bx(&q,stereo_meq,ARRAY_SIZE(stereo_meq))==-EPERM);
            }
        } else if (data==realverbst) {
            const u32 zeros[16]={};
            assert(!read_bx(&q,6,155,zeros,13) && read_bx(&q,6,155,zeros,12)==-EPERM);
            assert(!read_bx(&q,6,405,zeros,8) && read_bx(&q,6,405,zeros,9)==-EPERM);
            assert(edit_bx(&q,rv_eq,ARRAY_SIZE(rv_eq))==-EPERM);
            assert(!edit_bx(&q,diffusion,ARRAY_SIZE(diffusion)) && in->mkii_sequence==412);
            assert(!edit_bx(&q,rv_eq,ARRAY_SIZE(rv_eq)) && in->mkii_sequence==415);
        } else if (data==cs1st) {
            const u32 zeros[16]={};
            assert(!read_bx(&q,6,127,zeros,3) && read_bx(&q,6,127,zeros,4)==-EPERM);
            /* Rate and depth have no sequence markers. */
            u32 mod[]={W(128,0x4503f000),W(129,0x460ed800),W(127,0),W(125,0x6fd9)};
            assert(!edit_bx(&q,mod,ARRAY_SIZE(mod)) && in->mkii_sequence==31);
            mod[3]=mod[7];
            assert(edit_bx(&q,mod,ARRAY_SIZE(mod))==-EPERM);
        } else if (data==raw_gain) {
            /* The gain frame advances separately from Distortion. */
            assert(in->mkii_raw_output==23 && in->mkii_sequence==6);
            assert(!read_bx(&q,14,7,width,2) && read_bx(&q,14,7,width,1)==-EPERM);
        } else if (data==solo) {
            const u32 zeros[4]={};
            assert(!read_bx(&q,13,11,zeros,4) && read_bx(&q,13,11,zeros,3)==-EPERM);
            solo[3]=ONE;
            assert(edit_bx(&q,solo,n)==-EPERM);
            solo[3]=0;
        } else if (data==tube) {
            const u32 zeros[12]={};
            assert(!read_bx(&q,10,7,zeros,12) && read_bx(&q,10,7,zeros,11)==-EPERM);
        } else if (!ln) {
            const u32 zeros[16]={};
            unsigned len=data==inflator ? 10 : 16;
            assert(!read_bx(&q,7,7,zeros,len) && read_bx(&q,7,7,zeros,len-1)==-EPERM);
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
}
int main(void)
{
    assert(ua_mkii_stereo_delay(0)==-1 && ua_mkii_stereo_delay(2048)==-1);
    assert(ua_mkii_stereo_delay(0xffffffffu)==-1);
    for (unsigned i=0;i<ARRAY_SIZE(recipes);i++)
        run(&recipes[i]);
    return 0;
}
''')


def test_ua610b_stereo_eq_requires_both_channel_values(monkeypatch):
    """Use a synthetic EQ frame with different mono and stereo gain tails."""
    import struct

    monkeypatch.syspath_prepend(str(csrc.DRIVER.parent / "mixer-engine"))
    from classic_table import _encode
    from grid_table import layout_for

    driver = live.live_source(monkeypatch)
    body = khost.body
    profiles = body("ua_mkii_classic.h")
    def frame(group, size):
        words = []
        for row, offset, count in layout_for("ua610bst").groups[group].writes:
            data = [68 - count] if count <= 0 else [0] * count
            words.extend(_encode(row, offset, data))
        assert len(words) == size
        words[-4:] = [1, 0, 2, 0]
        return words

    gain = frame(0, 453)
    words = frame(1, 128)
    words[17] = words[26] = 0x3f800000
    assert gain[386:442] == words[61:117]  # same tail at selector position zero
    # Substitute digests only in this test's local copy of the C source.
    for pin, values in (
        ("c614a242771a89232f49c516ec117b06283ec278ab53caad85e375e859806e86", gain[4:24]),
        ("a33deb9360599402500caeab28aab3ca582e3a6e72d9886155cb4e6f56427505", gain[32:378]),
        ("e038e8dcc6216e8d013293bf978b7b04e0f3cb14b8a67ac04843a83b6b916178", words[31:53]),
        ("1d4599386dd59661ea4eda0ced6bc1c738f73db6bb34a996c04fe54da5d658f2", words[61:117]),
        ("6a1ffc61149d340c5dd70e8d6b0de5d2fa01669317d8d48488157a352b080d20", words[-7:]),
        ("1145264efccd08b849a5a077695af037fff9ec6af093582c94de66714dae3d42", words[-7:-4] + [1, 1, 2, 2]),
    ):
        assert profiles.count(pin) == 1
        profiles = profiles.replace(pin, hashlib.sha256(struct.pack(f"<{len(values)}I", *values)).hexdigest())
    monkeypatch.setattr(khost, "body", lambda src: profiles if src == "ua_mkii_classic.h" else body(src))
    frames = live.strips.c_words("eq", words) + live.strips.c_words("gain", gain)
    live.swap.run(driver + frames.replace("const ", "") + r'''
int main(void)
{
    struct ua_mkii_classic mono={.id=2122}, paired={.id=2122,.stereo=true};
    u32 advance;
    (void)rows; (void)cmd;
    assert(ua_classic_write(&mono,eq,128,true,68,&advance) && advance==6);
    assert(!ua_classic_write(&paired,eq,128,true,68,&advance));
    eq[125]=1;
    assert(!ua_classic_write(&paired,eq,128,true,68,&advance));
    eq[127]=2;
    assert(ua_classic_write(&paired,eq,128,true,68,&advance) && advance==6);
    assert(!ua_classic_write(&mono,eq,128,true,68,&advance));
    assert(ua_classic_write(&mono,gain,453,true,68,&advance) && advance==9);
    assert(!ua_classic_write(&paired,gain,453,true,68,&advance));
    gain[450]=1;
    assert(!ua_classic_write(&paired,gain,453,true,68,&advance));
    gain[452]=2;
    assert(ua_classic_write(&paired,gain,453,true,68,&advance) && advance==9);
    assert(!ua_classic_write(&mono,gain,453,true,68,&advance));
    gain[377]=5;
    assert(!ua_classic_write(&paired,gain,453,true,68,&advance));
    return 0;
}
''')


def test_ampeg_stereo_staged_widths(monkeypatch):
    from test_mkii_ampeg import block
    import test_mkii_input_fx as physical

    assert 'MODULE_INFO(mkii_ampegst, "1");' in csrc.source("ua_core.c")
    source = physical.input_source(monkeypatch) + physical.INPUT_HELPERS
    rows = [[1, 10, 0xffffffff, 0], [1, 30, 6, 0],
            *[[3, 2048, 0x01000000 + k, 2] for k in (14, 15, 6, 7)], [1, 64, 8, 0],
            *[[1, 1024 if i in (10, 11, 12) else 48, 0x06000000 + i, 0] for i in range(7, 14)]]

    def blocks(row, count):
        return sum((block(row, i * 33, 33) for i in range(count)), [])

    # CREATE has a stereo directory and strip but a 1/1 effect. The final
    # page sets its widths twice before the first route observation.
    mono = [0x140006, 0x06000001, 2, 1, 1, 4]
    create = [0x14000a, 0, 0xa4, 0x40000000, 2, 2, 0x22, 2, 0x83e, 2248,
              0x140007, 0x01000000, 0xc, 0x40000000, 2, 2, 256,
              0x140004, 0x01000010, 0, 200, *mono]
    create += blocks(10, 26) + block(10, 858, 28)
    first = blocks(11, 28)
    last = blocks(12, 9) + block(12, 297, 8)
    for i in range(305, 497, 48):
        last += block(12, i, 33) + block(12, i + 33, 15)
    mono_last = last + mono
    last += [0x140005, 0x06000001, 0, 2, 2, 0x140006, 0x06000001, 2, 2, 2, 4]
    assert list(map(len, (create, first, last))) == [994, 1008, 562]
    pin = live.classic.recipe_pin(dict(
        render_id=2248, scratch=[512, 288, 0], private_rows=rows, commands=create,
        resources=[live.module(64, 0xf00001, 0x02000000, 3), live.module(60, 0xf00002, 1, 2)]))
    body = khost.body
    profiles, n = re.subn(r'(\.id = 2248, .*\.stereo = true,\s*\.pin = ")[0-9a-f]{64}',
                          rf'\g<1>{pin}', body("ua_mkii_classic.h"))
    assert n == 1
    # Pin both synthetic tails, then verify neither works with the wrong width.
    pins = profiles.split("pins[UA_AMPEG_PAGES] = {")[1].split("static const u32 mono_tail")[0]
    for old, words in zip(re.findall("[0-9a-f]{64}", pins), (first, mono_last, last), strict=True):
        profiles = profiles.replace(old, hashlib.sha256(struct.pack(f"<{len(words)}I", *words)).hexdigest())
    monkeypatch.setattr(khost, "body", lambda src: profiles if src == "ua_mkii_classic.h" else body(src))
    source += "static struct ua_plugin_private amp_rows[] = {" + ",".join(
        "{" + ",".join(map(str, r)) + "}" for r in rows) + "};\n"
    for name, words in (("cold", create), ("first", first), ("last", last), ("mono_last", mono_last)):
        source += live.strips.c_words(name, words).replace("const ", "")
    live.swap.run(source + r'''
static struct ua_plugin_instance amp(unsigned lane)
{
    struct ua_plugin_instance q=lane_stage(lane,2248);
    uintptr_t p=(uintptr_t)cold;
    q.reserved[0]=((25+lane)<<16)|(24+lane);
    q.reserved[1]=ARRAY_SIZE(cold);
    q.reserved[2]=(u32)p;
    q.reserved[3]=(u64)p>>32;
    q.n_private=ARRAY_SIZE(amp_rows);
    q.privates=(uintptr_t)amp_rows;
    return q;
}
static int write_amp(struct ua_plugin_instance *q,u32 *data,unsigned nw)
{
    uintptr_t p=(uintptr_t)data;
    struct ua_plugin_instance req={
        .struct_size=sizeof(*q), .op=UA_PLUGIN_INST_SERVICE, .handle=q->handle, .epoch=q->epoch,
        .reserved={0,nw,(u32)p,(u64)p>>32}
    };
    return SEND(req);
}
static int width(struct ua_plugin_instance *q,unsigned row)
{
    u32 out[2];
    struct ua_plugin_instance req={
        .struct_size=sizeof(*q), .op=UA_PLUGIN_INST_SERVICE, .handle=q->handle, .epoch=q->epoch,
        .reserved={(row<<24)|1,0,0,0,2}, .privates=(uintptr_t)out
    };
    observed=2;
    return SEND(req);
}
int main(void)
{
    struct snd_pcm_runtime runtime[2]={};
    struct snd_pcm_substream play={&dev,0,runtime}, rec={&dev,1,runtime+1};
    direct_session(4,&rec,&play);
    struct ua_plugin_instance q=amp(1), lanes[2];
    u32 gain[]={0x00140004,0x0d000001,0,0x3f800000};
    assert(!ua_mkii_classic_lookup(128,2248) && SEND(q)==-EPERM);
    q=amp(0);
    q.reserved[0]=0x00200018;
    assert(SEND(q)==-EPERM);
    q=amp(0);
    cold[30]++;
    assert(SEND(q)==-EPERM && !host.board_queries);
    cold[30]--;
    assert(ua_ampeg_initialize(1,mono_last,557,false) && !ua_ampeg_initialize(1,last,562,false));
    for (unsigned i=0;i<2;i++) {
        q=amp(2*i);
        bq_table[2248-0x800]=1;
        assert(SEND(q)==-EACCES && !q.handle && host.n_instances==i);
        bq_table[2248-0x800]=0x81000000;
        q=amp(2*i);
        assert(!SEND(q) && host.board_queries==2*(i+1) && host.n_instances==i+1);
        struct ua_plugin_inst *in=owned(&file_a,&q);
        assert(in->mkii_profile->stereo && ua_mkii_units(in)==2 && !in->mkii_ampeg_pages);
        u32 taps[2];
        assert(ua_mkii_insert_recipe(in->rows,in->n_priv,cold,994,&host,in->mkii_profile,taps));
        const unsigned fields[]={4,5,14,15,20,24,25,26};
        for (unsigned j=0;j<ARRAY_SIZE(fields);j++) {
            cold[fields[j]]^=3;
            assert(!ua_mkii_insert_recipe(in->rows,in->n_priv,cold,994,&host,in->mkii_profile,taps));
            cold[fields[j]]^=3;
        }
        struct ua_plugin_instance start={
            .struct_size=sizeof(q), .op=UA_PLUGIN_INST_START, .handle=q.handle, .epoch=q.epoch
        };
        unsigned sent=nbells;
        assert(SEND(start)==-EPERM && width(&q,0)==-EPERM && write_amp(&q,last,562)==-EPERM);
        first[3]++;
        assert(write_amp(&q,first,1008)==-EPERM && nbells==sent);
        first[3]--;
        assert(!write_amp(&q,first,1008) && in->mkii_ampeg_pages==1);
        sent=nbells;
        assert(SEND(start)==-EPERM && width(&q,1)==-EPERM && write_amp(&q,first,1008)==-EPERM);
        assert(write_amp(&q,mono_last,557)==-EPERM);
        const unsigned tail[]={3,554,555,559,560,561};
        for (unsigned j=0;j<ARRAY_SIZE(tail);j++) {
            last[tail[j]]^=3;
            assert(write_amp(&q,last,562)==-EPERM);
            last[tail[j]]^=3;
        }
        assert(nbells==sent && !in->mkii_taps && !write_amp(&q,last,562));
        assert(in->mkii_ampeg_pages==2 && !in->mkii_taps && !in->started);
        assert(write_amp(&q,last,562)==-EPERM && write_amp(&q,gain,4)==-EPERM);
        assert(!width(&q,0) && !width(&q,1) && SEND(start)==-EPERM && !width(&q,6));
        start=checked_start(&q);
        assert(!SEND(start) && in->mkii_taps==127 && caps()==(i ? 12 : 15));
        assert(write_amp(&q,gain,4)==-EPERM && !width(&q,0) && write_amp(&q,gain,4)==-EPERM);
        assert(!width(&q,6) && !write_amp(&q,gain,4) && in->mkii_sequence==1);
        assert(write_amp(&q,last,562)==-EPERM);
        lanes[i]=q;
    }
    assert(!destroy(&file_a,lanes[0].handle) && caps()==15);
    check_tap(&lanes[1]);
    assert(!destroy(&file_a,lanes[1].handle) && caps()==3);
    /* A cancelled load must also release both units, including mid-page. */
    for (unsigned pages=0;pages<=2;pages++) {
        q=amp(0);
        assert(!SEND(q) && !owned(&file_a,&q)->mkii_ampeg_pages);
        if (pages) assert(!write_amp(&q,first,1008));
        if (pages==2) assert(!write_amp(&q,last,562));
        assert(owned(&file_a,&q)->mkii_ampeg_pages==pages);
        assert(!destroy(&file_a,q.handle) && !host.n_instances && caps()==3);
    }
    stop_pcm(&rec,&play);
    ua_plugin_file_release(&file_a);
    stop_strips();
    finish();
    return 0;
}
''')
