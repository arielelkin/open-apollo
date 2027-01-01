# SPDX-License-Identifier: GPL-2.0-only
"""Synthetic mono 88RS transactions on the existing fake Twin rings."""
import hashlib
import re
import struct

import khost
import test_mkii_live_insert as live
import test_mkii_input_fx as physical


def block(row, word, count=1, value=0):
    return [0x140003 + count, (row << 24) | word, 0, *([value] * count)]


def legacy_pair(start, seq):
    return (block(6, 14, value=seq) + block(6, start, 8)
            + block(6, start + 8, 8) + block(6, 75, value=seq))


def legacy_enable(seq):
    words = sum((legacy_pair(27 + 16 * i, seq + i) for i in range(3)), [])
    for offset in (177, 14, 22, 75, 93, 79, 80, 84, 85, 86, 87, 81, 82, 83, 88, 163,
                   14, 23, 24, 25, 17, 18, 21, 26, 19, 16, 15, 20, 75):
        value = 0
        if offset in (14, 75):
            value = seq + (3 if len(words) < 150 else 5)
        elif offset in (79, 88):
            value = seq + 4
        elif offset in (15, 20):
            value = 0x3f800000
        words += block(6, offset, value=value)
    return words


def gain(start, seq):
    words = block(21, 7, value=seq)
    if start in (138, 164):
        words += block(21, start, 26)
    else:
        for i in range(3):
            words += block(21, start + i * 33, 33)
        words += block(21, start + 99, 17 if start == 22 else 15)
        for offset in range(304 + (start == 190), 324, 2):
            words += block(21, offset)
    return words + block(21, 324, value=seq)


def enable(seq):
    power = block(17, 8, 10)
    power[7] = power[3] = 0x3f800000  # Synthetic wet mix, dry remains zero.
    return (block(22, 0, value=33) + block(17, 7, value=seq) + power
            + block(17, 18, value=seq) + block(20, 7, value=seq + 1)
            + block(20, 8, 8) + block(20, 16, value=seq + 1))


def setters(rid):
    """Synthetic complete extra banks, including both repeated modern latches."""
    seq = 800
    if rid == 2080:
        route = legacy_enable(seq - 3)[90:150]
        output = legacy_enable(seq - 5)[150:]
        yield route + legacy_enable(seq - 3)[150:], 9
        yield output + legacy_enable(seq - 2)[90:150] + block(6, 175), 9
        yield output, 3
        yield route + block(6, 153), 6
        route[3] = 0xffffffff
        yield route + block(6, 176), 6
        yield legacy_pair(27, seq), 3
        yield block(6, 164) + block(6, 165), 0
        yield block(6, 178), 0
        yield block(6, 181), 0
    else:
        switch = enable(seq)
        switch[3] = 63
        yield switch, 6
        main = switch[4:25]
        yield main, 3
        dynamics = enable(seq - 1)[25:]
        yield dynamics, 3
        yield block(22, 47) + dynamics, 3
        yield block(22, 45) + block(22, 46), 0
        yield block(22, 50), 0
        yield block(22, 53), 0
        yield (block(22, 48) + block(22, 49, value=0xffffffff)) * 2, 0
        for row, start, count, end in ((19, 20, 8, 28), (19, 8, 11, 28), (21, 8, 14, 324)):
            yield block(row, 7, value=seq) + block(row, start, count) + block(row, end, value=seq), 3
        timing = []
        for n in (seq, seq + 1):
            part = block(22, 21, 10)
            part[3] = part[-1] = n
            timing += block(22, 37) + part
        yield timing, 6


def test_neve(monkeypatch):
    driver = physical.input_source(monkeypatch) + physical.INPUT_HELPERS
    body = khost.body
    profiles = body('ua_mkii_classic.h')
    # Substitute synthetic recipe and fixed-payload digests only in the fake kernel.
    rows = [[1, 10, 0xffffffff, 0], [1, 30, 6, 0],
            *[[3, 2048, 0x01000000 + k, 2] for k in (14, 15, 6, 7)], [1, 185, 8, 0],
            *[[2, 325 if i == 21 else 32, 0x06000000 + i + 100, 0] for i in range(7, 23)]]
    physical_calls = ''
    for rid in (2080, 2190):
        cmd = [0x14000a, 0, 0xa4, 0x40000000, 1, 1, 0x22, 2, 0x83e, rid,
               0x140007, 0x01000000, 0xc, 0x40000000, 1, 1, 256,
               0x140006, 0x06000001, 2, 1, 1, 4]
        pin = live.classic.recipe_pin(dict(
            render_id=rid, scratch=[512, 288, 0], private_rows=rows, commands=cmd,
            resources=[live.module(64, 0xf00001, 0x02000000, 3), live.module(60, 0xf00002, 1, 2)]))
        profiles, n = re.subn(rf'(\.id = {rid}, \.first_sequence = \d+,\s+\.pin = ")[0-9a-f]{{64}}', rf'\g<1>{pin}', profiles)
        assert n == 1
        # Match the carrier and private row counts independently for each input recipe.
        mic_rows = [[1, 10, 0xffffffff, 0], [1, 56, 6, 0],
                    *[[1, 4, 0x01000000 + k, 0] for k in range(20, 28)],
                    [1, 185, 8, 0], *[[2, 325 if k == 25 else 32, 0x0a000000 + k + 100, 0]
                                      for k in range(11, 13 if rid == 2080 else 38)]]
        driver += (f'static struct ua_plugin_private mic_{rid}[] = {{' +
                   ','.join('{' + ','.join(map(str, r)) + '}' for r in mic_rows) + '};\n')
        for record in (0, 1):
            delay = 145 if record and rid == 2190 else 200
            stage = [*cmd[:8], 0x846, rid,
                     0x140008, 0x01000000, 4, 0x40000000, 1, 1, 0 if record else 4, 256,
                     0x140004, 0x01000010, 0, delay,
                     0x140006, 0x0a000001, 2, 1, 1, 4 if record else 0]
            if rid == 2190:
                stage += block(21, 8, 2)
                stage[-2] = 0x3f800000
            pin = live.classic.recipe_pin(dict(
                render_id=rid, scratch=[512, 288, 0], private_rows=mic_rows, commands=stage,
                resources=[live.module(64, 0xf00001, 0x02000000, 3), live.module(60, 0xf00002, 1, 2)]))
            tag = r' \.record = true,' if record else ''
            profiles, n = re.subn(rf'(\.id = {rid}, \.first_sequence = \d+, \.input = true,' + tag
                                  + r'\s*\.pin = ")[0-9a-f]{64}', rf'\g<1>{pin}', profiles)
            assert n == 1
            name = f'mic_{rid}_{record}'
            driver += live.strips.c_words(name, stage).replace('const ', '')
            physical_calls += (f'mic({rid}, {record}, {name}, ARRAY_SIZE({name}), '
                               f'mic_{rid}, ARRAY_SIZE(mic_{rid}));\n')
    # Other effects have conditional pins too. Replace only the Neve pair.
    legacy_pin = hashlib.sha256(bytes(2 * 4)).hexdigest()
    modern_pin = hashlib.sha256(bytes(7 * 4)).hexdigest()
    profiles, n = re.subn(r'(const char \*pin = legacy \?\s*)"[0-9a-f]{64}"\s*:\s*"[0-9a-f]{64}";',
                          rf'\1"{legacy_pin}" : "{modern_pin}";', profiles)
    assert n == 1
    monkeypatch.setattr(khost, 'body', lambda src: profiles if src == 'ua_mkii_classic.h' else body(src))
    driver += 'static struct ua_plugin_private fx_rows[] = {' + ','.join(
        '{' + ','.join(map(str, r)) + '}' for r in rows) + '};\n'
    edits = [(2080, [legacy_enable(130), legacy_pair(43, 148), legacy_pair(59, 151)]),
             (2190, [enable(64), *(gain(offset, 70 + 3 * i) for i, offset in enumerate((22, 138, 164, 190)))])]
    calls = ''
    for rid, batches in edits:
        calls += f'begin({rid});\n'
        for i, words in enumerate(batches):
            name = f'edit_{rid}_{i}'
            driver += live.strips.c_words(name, words).replace('const ', '')
            delta = 3 if i else (18 if rid == 2080 else 6)
            calls += f'edit({name}, ARRAY_SIZE({name}), {delta});\n'
        for i, (words, delta) in enumerate(setters(rid)):
            name = f'extra_{rid}_{i}'
            driver += live.strips.c_words(name, words).replace('const ', '')
            calls += f'check_setter({name}, ARRAY_SIZE({name}), {delta});\n'
        calls += 'assert(!destroy(&file_a,fx.handle));\n'
    live.swap.run(driver + r'''
static struct ua_plugin_instance fx;
static void begin(unsigned id)
{
    bq_table[id-0x800]=0x81000000;
    fx=lane_stage(2,id);
    fx.n_private=ARRAY_SIZE(fx_rows);
    fx.privates=(uintptr_t)fx_rows;
    unsigned queries=host.board_queries;
    struct ua_plugin_instance bad=fx;
    bad.reserved[0]=0x00200018;
    for (unsigned lanes=1;lanes<=2;lanes++) {
        host.mkii_virtual=lanes;
        assert(SEND(bad)==-EPERM && host.board_queries==queries);
    }
    host.mkii_virtual=4;
    bad.reserved[0]=0x00200000;
    assert(SEND(bad)==-EPERM && host.board_queries==queries);
    bad.reserved[0]=0x00190018;
    assert(SEND(bad)==-EPERM && host.board_queries==queries);
    bad=fx;
    bad.reserved[4]++;
    assert(SEND(bad)==-EPERM && host.board_queries==queries);
    assert(!SEND(fx) && host.board_queries==queries+1);
    confirm(&fx);
    const struct ua_mkii_classic *p=owned(&file_a,&fx)->mkii_profile;
    assert(!p->stereo && !p->input && !ua_mkii_classic_lookup(id==2080 ? 15 : 16,id));
    const unsigned meter=id==2080 ? 183 : 139, count=id==2080 ? 2 : 6;
    for (unsigned variant=0;variant<3;variant++) {
        struct ua_mkii_classic profile=*p;
        profile.input=variant==1;
        profile.stereo=variant==2;
        const unsigned row=profile.input ? 10 : 6;
        assert(ua_classic_read(&profile,row,meter,count,true,true));
        assert(!ua_classic_read(&profile,row,meter,count,true,false));
        assert(!ua_classic_read(&profile,row,meter,count,false,true));
        assert(!ua_classic_read(&profile,row,meter,count+1,true,true));
        assert(!ua_classic_read(&profile,row,meter,count-1,true,true));
        assert(!ua_classic_read(&profile,row,meter-1,count,true,true));
        assert(!ua_classic_read(&profile,row+1,meter,count,true,true));
    }
    if (id==2080) {
        assert(ua_classic_read(p,6,175,8,false,false) && !ua_classic_read(p,6,175,8,true,true));
        assert(ua_classic_read(p,6,43,16,true,true) && ua_classic_read(p,6,80,8,true,true));
        assert(!ua_classic_read(p,6,5,1,true,true) && !ua_classic_read(p,6,79,1,true,true));
        assert(!ua_classic_read(p,6,80,9,true,true) && !ua_classic_read(p,6,88,1,false,false));
    } else {
        assert(ua_classic_read(p,21,55,15,false,false) && !ua_classic_read(p,21,55,15,true,true));
        assert(ua_classic_read(p,21,55,16,true,true) && ua_classic_read(p,21,323,2,true,true));
        assert(ua_classic_read(p,22,0,1,true,true) && !ua_classic_read(p,22,0,1,false,false));
        assert(!ua_classic_read(p,22,0,2,true,true) && !ua_classic_read(p,21,323,1,true,true));
    }
}
static void edit(u32 *data, unsigned n, unsigned delta)
{
    struct ua_plugin_inst *in=owned(&file_a,&fx);
    u32 next=in->mkii_sequence, advance;
    uintptr_t ptr=(uintptr_t)data;
    struct ua_plugin_instance req={
        .struct_size=sizeof(req), .op=UA_PLUGIN_INST_SERVICE, .handle=fx.handle, .epoch=fx.epoch,
        .reserved={0,n,(u32)ptr,(u64)ptr>>32}
    };
    const struct ua_mkii_classic *p=in->mkii_profile;
    assert(!ua_classic_write(p,data,n,false,next,&advance));
    assert(!ua_classic_write(p,data,n-1,true,next,&advance));
    assert(!ua_classic_write(p,data,n,true,next+1,&advance));
    for (unsigned i=0;i<n;i++) {
        u32 saved=data[i];
        data[i]=0x7f800000;
        assert(!ua_classic_write(p,data,n,true,next,&advance));
        data[i]=saved;
    }
    if (n==174 || n==176) {
        data[79]=0x3f800001;
        assert(!ua_classic_write(p,data,n,true,next,&advance));
        data[79]=0;
    }
    if (delta==6) {
        /* Even an in-range bypass mix with current markers must fail before publication. */
        unsigned sent=nbells;
        assert(next==64 && data[11]==0x3f800000 && !data[12]);
        data[11]=0;
        data[12]=0x3f800000;
        assert(SEND(req)==-EPERM && nbells==sent && in->mkii_sequence==next);
        data[11]=0x3f800000;
        data[12]=0;
    }
    if (delta>3) {
        unsigned fixed=delta==18 ? 7 : 12;
        data[fixed]=1;
        assert(SEND(req)==-EPERM && in->mkii_sequence==next);
        data[fixed]=0;
    }
    unsigned ch=fx.reserved[0]&1;
    if (p->input) {
        direct(ch,true);
        unsigned sent=nbells;
        /* A monitored input accepts coefficients but cannot be torn down.
         * A stale source is still refused before any write. */
        assert(destroy(&file_a,fx.handle)==-EADDRINUSE && nbells==sent && in->mkii_sequence==next);
        dev.mixer_rb_data[0]^=BIT(6*ch);
        sent=nbells;
        assert(SEND(req)==-EADDRINUSE && nbells==sent && in->mkii_sequence==next);
        dev.mixer_rb_data[0]^=BIT(6*ch);
        assert(in->mkii_post_taps==15);
    }
    assert(!SEND(req) && in->mkii_sequence==next+delta);
    if (p->input) {
        u32 value;
        struct ua_plugin_instance read={
            .struct_size=sizeof(fx), .op=UA_PLUGIN_INST_SERVICE, .handle=fx.handle, .epoch=fx.epoch,
            .reserved={0,0,0,0,1}, .privates=(uintptr_t)&value
        };
        assert(!in->mkii_post_taps);
        check_mode(ch,"pending");
        /* Observe the changed bank before reconfirming the directory and both taps. */
        read.reserved[0]=p->id==2080 ? 0x0a00000e : delta==6 ? 0x1a000000 : 0x19000007;
        observed=p->id==2080 ? next+(delta==18 ? 5 : 0) : delta==6 ? 33 : next;
        assert(!SEND(read) && value==observed);
        route_reads(fx,ch,p->record,true);
        direct(ch,false);
        assert(in->mkii_post_taps==15 && !input_busy(ch,true));
        check_mode(ch,p->record ? "rec" : "mon");
    }
    assert(SEND(req)==-EPERM && in->mkii_sequence==next+delta);
}
static void check_setter(u32 *data, unsigned n, unsigned delta)
{
    struct ua_mkii_classic p=*owned(&file_a,&fx)->mkii_profile;
    u32 advance;
    for (unsigned shift=0; shift<=4; shift+=4) {
        p.input=!!shift;
        if (shift) {
            assert(!ua_classic_write(&p,data,n,true,800,&advance));
            for (unsigned k=0;k<n;k+=data[k]&0xffff)
                data[k+1]+=shift<<24;
        }
        assert(ua_classic_write(&p,data,n,true,800,&advance) && advance==delta);
        if (delta)
            assert(!ua_classic_write(&p,data,n,true,801,&advance));
        for (unsigned j=0;j<n;j++) {
            u32 saved=data[j];
            data[j]=0x7f800000;
            assert(!ua_classic_write(&p,data,n,true,800,&advance));
            data[j]=saved;
        }
    }
}
static void mic(unsigned id, bool record, u32 *stage, unsigned n,
                struct ua_plugin_private *layout, unsigned nr)
{
    unsigned ch=record ? 1 : 0;
    uintptr_t ptr=(uintptr_t)stage;
    fx=lane_stage(0,id);
    fx.reserved[0]=0x00200000 | ch;
    fx.reserved[1]=n;
    fx.reserved[2]=(u32)ptr;
    fx.reserved[3]=(u64)ptr>>32;
    fx.n_private=nr;
    fx.privates=(uintptr_t)layout;
    unsigned queries=host.board_queries;
    struct ua_plugin_instance bad=fx;
    bad.reserved[0]=0x00200018;
    assert(SEND(bad)==-EPERM && host.board_queries==queries);
    if (id==2190) {
        /* Keep the tap and delay intact but stage the stale dry mix. */
        assert(stage[n-2]==0x3f800000 && !stage[n-1]);
        stage[n-2]=0;
        stage[n-1]=0x3f800000;
        assert(SEND(fx)==-EPERM && host.board_queries==queries);
        stage[n-2]=0x3f800000;
        stage[n-1]=0;
    }
    assert(!SEND(fx));
    struct ua_plugin_inst *in=owned(&file_a,&fx);
    const struct ua_mkii_classic *p=in->mkii_profile;
    assert(p->input && p->record==record);
    check_route(fx,ch,record);
    u32 out, shifted[206];
    struct ua_plugin_instance read={
        .struct_size=sizeof(fx), .op=UA_PLUGIN_INST_SERVICE, .handle=fx.handle, .epoch=fx.epoch,
        .reserved={0,0,0,0,1}, .privates=(uintptr_t)&out
    };
    read.reserved[0]=id==2080 ? 0x0a00000e : 0x1a000000;
    observed=32;
    assert(!SEND(read) && out==observed);
    read.reserved[0]-=4u<<24;
    assert(SEND(read)==-EPERM);
    const u32 *legacy[]={edit_2080_0,edit_2080_1,edit_2080_2};
    const u32 *modern[]={edit_2190_0,edit_2190_1,edit_2190_2,edit_2190_3,edit_2190_4};
    const unsigned sizes[]={ARRAY_SIZE(edit_2190_0),ARRAY_SIZE(edit_2190_1),
                            ARRAY_SIZE(edit_2190_2),ARRAY_SIZE(edit_2190_3),ARRAY_SIZE(edit_2190_4)};
    for (unsigned i=0;i<(id==2080 ? ARRAY_SIZE(legacy) : ARRAY_SIZE(modern));i++) {
        const u32 *src=id==2080 ? legacy[i] : modern[i];
        unsigned size=id==2080 ? (i ? 30 : 206) : sizes[i];
        u32 delta;
        assert(!ua_classic_write(p,src,size,true,in->mkii_sequence,&delta));
        memcpy(shifted,src,size*sizeof(u32));
        for (unsigned k=0;k<size;k+=shifted[k]&0xffff)
            shifted[k+1]+=4u<<24;
        edit(shifted,size,i ? 3 : id==2080 ? 18 : 6);
    }
    assert(!destroy(&file_a,fx.handle));
    check_mode(ch,"none");
}
int main(void)
{
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play = {&dev, 0, runtime}, rec = {&dev, 1, runtime+1};
    direct_session(4,&rec,&play);
    struct ua_pool_usage baseline[4], after[4];
    assert(!ua_pool_read_usage(host.dsp[1].pools,baseline));
''' + calls + 'host.mkii_live_inputs=true;\n' + physical_calls + r'''
    assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(baseline,after,sizeof(after)));
    stop_pcm(&rec,&play);
    stop_strips();
    finish();
    return 0;
}
''')
