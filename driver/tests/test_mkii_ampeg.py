# SPDX-License-Identifier: GPL-2.0-only
"""Ampeg's three-page initializer on the synthetic live Twin rings."""
import hashlib
import re
import struct

import khost
import test_mkii_input_fx as physical
import test_mkii_live_insert as live


def block(row, word, count):
    return [0x140003 + count, (row << 24) | word, 0, *([0] * count)]


def test_staged_ampeg(monkeypatch):
    source = physical.input_source(monkeypatch) + physical.INPUT_HELPERS
    rows = [[1, 10, 0xffffffff, 0], [1, 30, 6, 0],
            *[[3, 2048, 0x01000000 + k, 2] for k in (14, 15, 6, 7)], [1, 64, 8, 0],
            *[[1, 1024 if i in (10, 11, 12) else 48, 0x06000000 + i, 0] for i in range(7, 14)]]
    tap = [0x140006, 0x06000001, 2, 1, 1, 4]
    create = [0x14000a, 0, 0xa4, 0x40000000, 1, 1, 0x22, 2, 0x83e, 2248,
              0x140007, 0x01000000, 0xc, 0x40000000, 1, 1, 256, *tap]

    def blocks(row, count):
        return sum((block(row, i * 33, 33) for i in range(count)), [])

    create += blocks(10, 26) + block(10, 858, 32)
    first = blocks(11, 28)
    last = blocks(12, 9) + block(12, 297, 8)
    for i in range(305, 497, 48):
        last += block(12, i, 33) + block(12, i + 33, 15)
    last += tap
    assert list(map(len, (create, first, last))) == [994, 1008, 557]
    pin = live.classic.recipe_pin(dict(
        render_id=2248, scratch=[512, 288, 0], private_rows=rows, commands=create,
        resources=[live.module(64, 0xf00001, 0x02000000, 3), live.module(60, 0xf00002, 1, 2)]))
    body = khost.body
    profiles = body('ua_mkii_classic.h')
    profiles, n = re.subn(r'(\.id = 2248, \.first_sequence = 1,\s+\.pin = ")[0-9a-f]{64}',
                          rf'\g<1>{pin}', profiles)
    assert n == 1
    # Change only the digests of the synthetic pages in the fake kernel.
    pins = profiles.split('pins[UA_AMPEG_PAGES] = {')[1].split('};')[0]
    for old, words in zip(re.findall('[0-9a-f]{64}', pins), (first, last), strict=True):
        profiles = profiles.replace(old, hashlib.sha256(struct.pack(f'<{len(words)}I', *words)).hexdigest())
    monkeypatch.setattr(khost, 'body', lambda src: profiles if src == 'ua_mkii_classic.h' else body(src))
    source += 'static struct ua_plugin_private amp_rows[] = {' + ','.join(
        '{' + ','.join(map(str, r)) + '}' for r in rows) + '};\n'
    for name, words in (('amp_create', create), ('amp_first', first), ('amp_last', last)):
        source += live.strips.c_words(name, words).replace('const ', '')
    live.swap.run(source + r'''
static struct ua_plugin_instance amp(void)
{
    struct ua_plugin_instance q=lane_stage(3,2248);
    uintptr_t p=(uintptr_t)amp_create;
    q.reserved[1]=ARRAY_SIZE(amp_create);
    q.reserved[2]=(u32)p;
    q.reserved[3]=(u64)p>>32;
    q.n_private=ARRAY_SIZE(amp_rows);
    q.privates=(uintptr_t)amp_rows;
    return q;
}
static struct ua_plugin_instance page(struct ua_plugin_instance *q,u32 *data,unsigned nw)
{
    uintptr_t p=(uintptr_t)data;
    return (struct ua_plugin_instance){
        .struct_size=sizeof(*q), .op=UA_PLUGIN_INST_SERVICE, .handle=q->handle, .epoch=q->epoch,
        .reserved={0,nw,(u32)p,(u64)p>>32}
    };
}
static void controls(const struct ua_mkii_classic *p)
{
    u32 delta=5;
    u32 volume[]={
        0x140008,0x0a0001a5,0,0,0,0,0,0,
        0x140008,0x0a0001b4,0,0,0,0,0,0,
        0x140004,0x0a0001d7,0,0x3f800000,
    };
    u32 tone[]={
        0x140008,0x0a0001f1,0,0,0x42800000,0,0x43700000,0,
        0x140008,0x0a000200,0,0,0,0,0,0,
        0x140008,0x0a00020f,0,0x3f800000,0,0,0,0,
        0x140004,0x0a000223,0,0x3f800000,
    };
    u32 unpinned[220]={0x140008,0x0d00001c};
    assert(ua_classic_read(p,13,0,3,false,false) && !ua_classic_read(p,13,0,3,true,true));
    assert(ua_classic_read(p,11,1392,2,false,false) && !ua_classic_read(p,11,1392,2,true,true));
    assert(ua_classic_read(p,10,197,16,true,true) && !ua_classic_read(p,10,198,16,true,true));
    assert(!ua_classic_read(p,10,213,1,true,true) && !ua_classic_read(p,10,213,1,false,false));
    assert(ua_classic_write(p,volume,20,true,1,&delta) && !delta);
    assert(!ua_classic_write(p,volume,20,false,1,&delta));
    volume[2]=1;
    assert(!ua_classic_write(p,volume,20,true,1,&delta));
    assert(ua_classic_write(p,tone,28,true,1,&delta) && !delta);
    tone[11]=0x40000000;
    assert(!ua_classic_write(p,tone,28,true,1,&delta));
    tone[11]=0;
    tone[25]--;
    assert(!ua_classic_write(p,tone,28,true,1,&delta));
    assert(!ua_classic_write(p,unpinned,8,true,1,&delta));
    assert(!ua_classic_write(p,unpinned,220,true,1,&delta));
}
static void run(bool stop)
{
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play={&dev,0,runtime}, rec={&dev,1,runtime+1};
    direct_session(4,&rec,&play);
    struct ua_plugin_instance q=amp();
    struct ua_plugin_instance bad=q;
    host.mkii_virtual=2;
    bad.reserved[0]=0x00200018;
    assert(SEND(bad)==-EPERM);
    host.mkii_virtual=4;
    bad.reserved[0]=0x00200000;
    assert(SEND(bad)==-EPERM);
    amp_create[30]++;
    assert(SEND(q)==-EPERM && !host.board_queries);
    amp_create[30]--;
    bq_table[2248-0x800]=1;
    assert(SEND(q)==-EACCES && !host.n_instances && caps()==3);
    bq_table[2248-0x800]=bq_table[2075-0x800]=0x81000000;
    struct ua_plugin_instance peer=lane_stage(0,2075);
    assert(!SEND(peer));
    bad=page(&peer,amp_first,1008);
    assert(SEND(bad)==-EPERM);
    confirm(&peer);
    q=amp();
    assert(!SEND(q) && caps()==12 && host.n_instances==2);
    struct ua_plugin_inst *in=owned(&file_a,&q);
    controls(in->mkii_profile);
    struct ua_plugin_instance a=page(&q,amp_first,1008), b=page(&q,amp_last,557);
    struct ua_plugin_instance start={
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_START, .handle=q.handle, .epoch=q.epoch
    };
    u32 value;
    struct ua_plugin_instance read={
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_SERVICE, .handle=q.handle, .epoch=q.epoch,
        .reserved={7,0,0,0,1}, .privates=(uintptr_t)&value
    };
    u32 gain[]={0x00140004,0x0d000001,0,0x3f800000};
    struct ua_plugin_instance edit=page(&q,gain,4);
    unsigned sent=nbells, writes=host.dsp[1].writes;
    assert(SEND(b)==-EPERM && SEND(read)==-EPERM && SEND(start)==-EPERM && SEND(edit)==-EPERM);
    bad=a;
    bad.reserved[0]=7;
    bad.reserved[4]=1;
    bad.privates=(uintptr_t)&value;
    assert(SEND(bad)==-EPERM);
    bad=a;
    bad.epoch++;
    assert(SEND(bad)==-ESTALE);
    bad=a;
    bad.reserved[1]-=36;
    assert(SEND(bad)==-EPERM);
    amp_first[500]++;
    assert(SEND(a)==-EPERM);
    amp_first[500]--;
    assert(!in->mkii_ampeg_pages && nbells==sent && !in->mkii_taps);
    assert(!SEND(a) && in->mkii_ampeg_pages==1 && host.dsp[1].writes==writes+28);
    assert(SEND(a)==-EPERM && SEND(read)==-EPERM && SEND(start)==-EPERM && caps()==12);
    check_tap(&peer);
    sent=nbells;
    amp_last[556]=0;
    assert(SEND(b)==-EPERM);
    amp_last[556]=4;
    amp_last[4]++;
    assert(SEND(b)==-EPERM && nbells==sent);
    amp_last[4]--;
    if (stop) {
        on_tick=stop_in_service;
        assert(SEND(b)==-ESTALE && !on_tick && host.mkii_failed && !caps());
        assert(in->mkii_ampeg_pages==1 && !in->started && !in->mkii_taps);
        assert(host.dsp[1].quarantined && SEND(b)==-ESTALE);
        assert(destroy(&file_a,q.handle)==-EBUSY);
        stop_pcm(&rec,&play);
        assert(destroy(&file_a,q.handle)==-EIO);
        assert(destroy(&file_a,peer.handle)==-ESTALE);
        assert(host.dsp[1].quarantined && !host.n_instances && !host.dsp[1].releases);
    } else {
        assert(!SEND(b) && in->mkii_ampeg_pages==2 && !in->started && in->mkii_sequence==1);
        assert(host.dsp[1].writes==writes+47 && !in->mkii_taps);
        assert(SEND(a)==-EPERM && SEND(b)==-EPERM && SEND(edit)==-EPERM && caps()==12);
        confirm(&q);
        assert(SEND(a)==-EPERM && SEND(b)==-EPERM);
        assert(!SEND(edit) && in->mkii_sequence==1);
        gain[3]=0x7f800000;
        assert(SEND(edit)==-EPERM);
        check_tap(&q);
        assert(!destroy(&file_a,q.handle));
        q=amp();
        assert(!SEND(q) && !owned(&file_a,&q)->mkii_ampeg_pages && caps()==12);
        b=page(&q,amp_last,557);
        assert(SEND(b)==-EPERM && !destroy(&file_a,q.handle));
        check_tap(&peer);
        assert(!destroy(&file_a,peer.handle));
        stop_pcm(&rec,&play);
    }
    ua_plugin_file_release(&file_a);
    if (!stop) stop_strips();
    finish();
}
int main(void)
{
    run(false);
    run(true);
    return 0;
}
''')
