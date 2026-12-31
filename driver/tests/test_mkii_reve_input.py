# SPDX-License-Identifier: GPL-2.0-only
"""Synthetic physical Rev E route, exact span and singleton admission."""

import re

import csrc
import khost
import test_mkii_input_fx as physical
import test_mkii_live_insert as live


def test_reve_input_diagnostic(monkeypatch):
    source = physical.input_source(monkeypatch) + physical.INPUT_HELPERS
    body = khost.body
    profiles = body("ua_mkii_classic.h")
    rows = [[1, 10, 0xffffffff, 0], [1, 56, 6, 0],
            *[[1, 4, 0x01000000 + k, 0] for k in range(20, 28)],
            [1, 430, 8, 0], *[[1, 55, 0x0a000000 + k, 0] for k in range(200, 207)]]
    source += 'static struct ua_plugin_private rev_rows[] = {' + ','.join(
        '{' + ','.join(map(str, r)) + '}' for r in rows) + '};\n'
    for mode, record in (("rec", True), ("mon", False)):
        cmd = [0x14000a, 0, 0xa4, 0x40000000, 1, 1, 0x22, 2, 0x846, 2120,
               0x140008, 0x01000000, 4, 0x40000000, 1, 1, 0 if record else 4, 256,
               0x140004, 0x01000010, 0, 145 if record else 200,
               0x140006, 0x0a000001, 2, 1, 1, 4 if record else 0]
        pin = live.classic.recipe_pin(dict(
            render_id=2120, scratch=[512, 288, 0], private_rows=rows, commands=cmd,
            resources=[live.module(64, 0xf00001, 0x02000000, 3), live.module(60, 0xf00002, 1, 2)]))
        profiles, count = re.subn(r'(ua_reve_' + mode + r' = \{[^}]*\.pin = ")[a-f0-9]{64}',
                                  rf'\g<1>{pin}', profiles)
        assert count == 1
        source += live.strips.c_words("rev_" + mode, cmd).replace("const ", "")
    profiles = '#define UA_REVE_DIAGNOSTIC 1\n#define UA_REVE_INPUT_DIAGNOSTIC 1\n' + profiles
    monkeypatch.setattr(khost, 'body', lambda src: profiles if src == 'ua_mkii_classic.h' else body(src))
    monkeypatch.syspath_prepend(str(csrc.DRIVER.parent / "mixer-engine"))
    from fet_table import _MODERN_FRAME, _encode
    fixed = {59: 12, 133: 12, 160: 64, 161: 0x3c800000, 157: 3, 51: 1, 61: 0x3f800000}
    words = []
    for row, offset, count in _MODERN_FRAME:
        words.extend(_encode(row + 4, offset, [fixed.get(offset + j, 0) for j in range(count)]))
    source += live.strips.c_words("rev_edit", words).replace("const ", "")
    live.swap.run(source + r"""
static void observe(struct ua_plugin_instance q)
{
    u32 out[16]={};
    struct ua_plugin_instance read={
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_SERVICE, .handle=q.handle, .epoch=q.epoch,
        .reserved={0x0a000099,0,0,0,7}, .privates=(uintptr_t)out
    };
    unsigned sent=nbells;
    assert(SEND(read)==-EPERM);
    read.reserved[4]=10;
    assert(SEND(read)==-EPERM);
    read.reserved[4]=9;
    read.reserved[0]=0x06000099;
    assert(SEND(read)==-EPERM && nbells==sent);
    read.reserved[0]=0x0a000099;
    observed=0x3f000000;
    assert(!SEND(read));
    assert(service_addr==owned(&file_a,&q)->lease[q.n_resources+10].base+153);
    for (unsigned i=0;i<9;i++) assert(out[i]==observed);
}
static void run(unsigned ch, bool record)
{
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play={&dev,0,runtime}, rec={&dev,1,runtime+1};
    direct_session(4,&rec,&play);
    struct ua_plugin_instance q=physical(ch,record), other=physical(ch^1,!record);
    u32 *cmd=record ? rev_rec : rev_mon;
    uintptr_t p=(uintptr_t)cmd;
    q.render_id=2120;
    q.reserved[1]=ARRAY_SIZE(rev_rec);
    q.reserved[2]=(u32)p;
    q.reserved[3]=(u64)p>>32;
    q.n_private=ARRAY_SIZE(rev_rows);
    q.privates=(uintptr_t)rev_rows;
    assert(SEND(q)==-EPERM);
    host.mkii_live_inputs=true;
    cmd[21]^=1;
    assert(SEND(q)==-EPERM && !host.board_queries);
    cmd[21]^=1;
    bq_table[2120-0x800]=1;
    struct ua_plugin_instance denied=q;
    assert(SEND(denied)==-EACCES && !host.n_instances);
    bq_table[2120-0x800]=bq_table[2054-0x800]=0x81000000;
    assert(!SEND(other));
    check_route(other,ch^1,!record);
    unsigned queries=host.board_queries;
    assert(SEND(q)==-EBUSY && host.board_queries==queries);
    assert(!destroy(&file_a,other.handle));
    assert(!SEND(q) && host.board_queries==queries+1);
    struct ua_plugin_inst *in=owned(&file_a,&q);
    assert(in && in->mkii_profile==(record ? &ua_reve_rec : &ua_reve_mon));
    observe(q);
    check_route(q,ch,record);
    observe(q);
    other=physical(ch^1,!record);
    assert(SEND(other)==-EBUSY && host.board_queries==queries+1);
    p=(uintptr_t)rev_edit;
    struct ua_plugin_instance write={
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_SERVICE, .handle=q.handle, .epoch=q.epoch,
        .reserved={0,ARRAY_SIZE(rev_edit),(u32)p,(u64)p>>32}
    };
    assert(!SEND(write) && in->mkii_sequence==15);
    assert(SEND(write)==-EPERM);
    observe(q);
    assert(!destroy(&file_a,q.handle) && !host.n_instances && !host.mkii_failed);
    check_mode(ch,"none");
    stop_pcm(&rec,&play);
    ua_plugin_file_release(&file_a);
    stop_strips();
    finish();
}
int main(void)
{
    for (unsigned ch=0;ch<2;ch++) {
        run(ch,true);
        run(ch,false);
    }
    return 0;
}
""")
