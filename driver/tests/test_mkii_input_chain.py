# SPDX-License-Identifier: GPL-2.0-only
"""Compiled fake rings. Distinct slots even when two use the same title."""
import re

import khost
import test_mkii_input_fx as physical
import test_mkii_live_insert as live
import test_mkii_neve as neve


def test_input_chain(monkeypatch):
    source = physical.input_source(monkeypatch) + physical.INPUT_HELPERS
    body = khost.body
    profiles = body("ua_mkii_classic.h")
    rows = [[1, 14, 0xffffffff, 0], [1, 56, 6, 0],
            *[[1, 4, 0x01000000 + k, 0] for k in range(20, 28)],
            [1, 185, 8, 0], [2, 32, 0x0a00006f, 0], [2, 32, 0x0a000070, 0],
            [1, 66, 10, 0], [2, 4, 0x0d000014, 2], [1, 4, 0x0d000015, 2],
            [1, 5, 0x0d00003c, 0], [1, 30, 0x0d000040, 0], [1, 18, 0x0d000041, 0],
            [1, 185, 12, 0], [2, 32, 0x1300006f, 0], [2, 32, 0x13000070, 0]]
    source += ('static struct ua_plugin_private chain_rows[] = {' +
               ','.join('{' + ','.join(map(str, r)) + '}' for r in rows) + '};\n')
    pins = []
    for mode, record in (("rec", True), ("mon", False)):
        words = [0x14000c, 0, 0xaa4, 0x40000000, 1, 1, 0x22, 4, 0x846, 2080, 2054, 2080,
                 0x140008, 0x01000000, 4, 0x40000000, 1, 1, 0 if record else 4, 256,
                 0x140004, 0x01000010, 0, 200]
        for base in (10, 13, 19):
            words.extend([0x140006, (base << 24) | 1, 2, 1, 1, 4 if record and base == 19 else 0])
        pins.append(live.classic.recipe_pin(dict(
            render_id=2080, scratch=[512, 288, 0], private_rows=rows, commands=words,
            resources=[live.module(64, 0xf00001, 0x02000000, 3), live.module(60, 0xf00002, 1, 2)])))
        source += live.strips.c_words("chain_" + mode, words).replace("const ", "")
    profiles, n = re.subn(r'(\{ 2080, 2054, 2080 \},\s*)"[0-9a-f]{64}",\s*"[0-9a-f]{64}"',
                          rf'\g<1>"{pins[0]}", "{pins[1]}"', profiles)
    assert n == 1
    monkeypatch.setattr(khost, "body", lambda src: profiles if src == "ua_mkii_classic.h" else body(src))
    source += live.strips.c_words("pair_words", neve.legacy_pair(43, 130)).replace("const ", "")
    live.swap.run(source + r'''
static struct ua_plugin_instance q;
static int sample(unsigned row, unsigned word, u32 expected)
{
    u32 value;
    struct ua_plugin_instance read={
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_SERVICE, .handle=q.handle, .epoch=q.epoch,
        .reserved={(row<<24)|word,0,0,0,1}, .privates=(uintptr_t)&value
    };
    observed=expected;
    int ret=SEND(read);
    if (!ret) {
        struct ua_plugin_inst *in=owned(&file_a,&q);
        assert(value==expected && service_addr==in->lease[in->n_res+row].base+word);
    }
    return ret;
}
static void route(bool rec, bool started)
{
    unsigned ch=q.reserved[0]&1;
    struct ua_plugin_instance start={
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_START, .handle=q.handle, .epoch=q.epoch
    };
    assert(!sample(0,7,0x846) && !sample(1,4,rec?0:4));
    assert(!sample(0,9,2080) && !sample(10,4,0));
    assert(!sample(0,11,2054) && !sample(13,4,0));
    assert(!sample(0,13,2080));
    assert(input_busy(ch,true));
    check_mode(ch,"pending");
    if (!started)
        assert(caps()==12 && SEND(start)==-EPERM);
    assert(!sample(19,4,rec?4:0));
    if (!started)
        assert(caps()==268 && !SEND(start));
}
static void run(bool record)
{
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play={&dev,0,runtime}, rec={&dev,1,runtime+1};
    direct_session(4,&rec,&play);
    host.mkii_live_inputs=true;
    bq_table[2080-0x800]=bq_table[2075-0x800]=0x81000000;
    unsigned ch=record?1:0;
    u32 *words=record?chain_rec:chain_mon;
    uintptr_t ptr=(uintptr_t)words;
    q=lane_stage(0,2080);
    q.reserved[0]=0x00200000|ch;
    q.reserved[1]=ARRAY_SIZE(chain_rec);
    q.reserved[2]=(u32)ptr;
    q.reserved[3]=(u64)ptr>>32;
    q.n_private=ARRAY_SIZE(chain_rows);
    q.privates=(uintptr_t)chain_rows;
    struct ua_plugin_instance fresh=q;
    words[29]^=4;
    assert(SEND(q)==-EPERM && !host.board_queries);
    words[29]^=4;
    struct ua_plugin_instance denied=q;
    assert(SEND(denied)==-EACCES && !host.n_instances);
    bq_table[2054-0x800]=0x81000000;
    assert(!SEND(q));
    route(record,false);
    route(record,true);
    check_mode(ch,record?"rec":"mon");
    struct ua_plugin_inst *in=owned(&file_a,&q);
    assert(!input_busy(ch,true) && caps()==15 && in->mkii_post_taps==255);
    assert(sample(0,15,0)==-EPERM && sample(10,45,0)==-EPERM);
    assert(!sample(13,45,0) && !sample(19,153,0));
    struct ua_plugin_instance second=lane_stage(0,2075);
    assert(!SEND(second));
    struct ua_plugin_instance start=checked_start(&second);
    assert(!SEND(start));
    assert(host.n_instances==2 && caps()==12);
    uintptr_t data=(uintptr_t)pair_words;
    struct ua_plugin_instance edit={
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_SERVICE, .handle=q.handle, .epoch=q.epoch,
        .reserved={0,ARRAY_SIZE(pair_words),(u32)data,(u64)data>>32}
    };
    for (unsigned i=0;i<ARRAY_SIZE(pair_words);i+=pair_words[i]&0xffff)
        pair_words[i+1]+=13u<<24;
    pair_words[5]-=9u<<24;
    assert(SEND(edit)==-EPERM);
    pair_words[5]+=9u<<24;
    assert(!SEND(edit));
    assert(in->mkii_chain.sequence[2]==133 && in->mkii_chain.sequence[0]==130);
    route(record,true);
    assert(SEND(edit)==-EPERM);
    for (unsigned i=0;i<ARRAY_SIZE(pair_words);i+=pair_words[i]&0xffff)
        pair_words[i+1]-=9u<<24;
    assert(!SEND(edit));
    route(record,true);
    for (unsigned i=0;i<ARRAY_SIZE(pair_words);i+=pair_words[i]&0xffff)
        pair_words[i+1]-=4u<<24;
    direct(ch,true);
    assert(SEND(edit)==-EPERM && destroy(&file_a,q.handle)==-EADDRINUSE);
    direct(ch,false);
    assert(!destroy(&file_a,q.handle) && caps()==15);
    check_tap(&second);
    /* Rebind the same strip repeatedly while a DAW peer stays live.
     * Each handle must begin with fresh sequences and no inherited taps. */
    for (unsigned i=0;i<8;i++) {
        record=!record;
        u32 old=q.handle;
        q=fresh;
        ptr=(uintptr_t)(record?chain_rec:chain_mon);
        q.reserved[2]=(u32)ptr;
        q.reserved[3]=(u64)ptr>>32;
        assert(!SEND(q) && q.handle!=old && caps()==12);
        in=owned(&file_a,&q);
        assert(!in->mkii_post_taps && !in->mkii_taps);
        assert(in->mkii_chain.sequence[2]==130 && in->mkii_chain.sequence[0]==130);
        route(record,false);
        route(record,true);
        check_mode(ch,record?"rec":"mon");
        direct(ch,true);
        assert(destroy(&file_a,q.handle)==-EADDRINUSE);
        direct(ch,false);
        assert(!destroy(&file_a,q.handle) && caps()==15);
        check_mode(ch,"none");
        check_tap(&second);
    }
    assert(!destroy(&file_a,second.handle) && !host.mkii_failed);
    stop_pcm(&rec,&play);
    ua_plugin_file_release(&file_a);
    stop_strips();
    finish();
}
int main(void)
{
    run(false);
    run(true);
    return 0;
}
''')
