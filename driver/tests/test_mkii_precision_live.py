# SPDX-License-Identifier: GPL-2.0-only
"""Software-only Mix Rack lifecycle with synthetic pins, modules and ring traffic."""
from hashlib import sha256
import re

import csrc
import khost
import test_mkii_input_fx as physical
import test_mkii_live_insert as live


def test_precision_diagnostic(monkeypatch):
    assert 'MODULE_INFO(mkii_precision, "2");' in csrc.source('ua_core.c')
    source = physical.input_source(monkeypatch) + physical.INPUT_HELPERS
    # Observe the directory as consumed by the simulated DSP after relocation.
    fpga = live.swap.license.fake.FPGA
    marker = 'unsigned int op = p[i] >> 16;'
    assert fpga.count(marker) == 1
    monkeypatch.setattr(live.swap.license.fake, 'FPGA', 'static u32 directory_id;\n' +
                        fpga.replace(marker, marker + '''
                    if (p[i] == 0x14000a && dw-i >= 10 && p[i+2] == 0xa4)
                        directory_id = p[i+9];'''))

    body = khost.body
    profiles = body('ua_mkii_classic.h')
    monkeypatch.syspath_prepend(str(csrc.DRIVER))
    import precision_pins
    digests, calls = set(), []
    for rid, first, end, size in ((2061, 20, 31, 24), (2062, 112, 115, 1),
                                  (2063, 32, 41, 3), (2063, 26, 41, 3)):
        for mode in ('mono', 'stereo', 'rec', 'mon'):
            stereo, mic, record = mode == 'stereo', mode in ('rec', 'mon'), mode == 'rec'
            width, effect = 2 if stereo else 1, 10 if mic else 6
            rows = [[1, 10, 0xffffffff, 0]]
            if mic:
                rows += [[1, 56, 6, 0], *[[1, 4, 0x01000000 + k, 0] for k in range(20, 28)]]
            else:
                rows += [[1, 30, 6, 0], *[[3, 2048, 0x01000000 + k, 2] for k in (14, 15, 6, 7)]]
            rows += [[1, 430, 8, 0], *[[1, 32, (effect << 24) + 200 + k, 0] for k in range(size - 1)]]
            # Distinct initialization words select the two Delay recipes sharing 2063.
            cmd = [0x14000a, 0, 0xa4, 0x40000000, width, width, 0x22, 2, 0x846 if mic else 0x83e, rid,
                   0x140008, 0x01000000, 4, 0x40000000, width, width, 4 if mode == 'mon' else 0, 256,
                   0x140004, 0x01000010, 0, 200,
                   0x140007, (effect << 24) + 1, 2, width, width, 0 if mode == 'mon' else 4, first]
            pin = live.classic.recipe_pin(dict(
                render_id=rid, scratch=[512, 288, 0], private_rows=rows, commands=cmd,
                resources=[live.module(64, 0xf00001, 0x02000000, 3), live.module(60, 0xf00002, 1, 2)]))
            flags = (r' \.stereo = true,' if stereo else r' \.input = true,' if mic else '')
            if record:
                flags += r' \.record = true,'
            profiles, count = re.subn(rf'(\.id = {rid}, \.first_sequence = {first},' + flags +
                                      r'\s*\.pin = ")[a-f0-9]{64}', rf'\g<1>{pin}', profiles)
            assert count == 1
            digests.add(precision_pins.digest(rid, first, stereo, (0x140004, 0x0600001b, 0, first)))
            name = f'{mode}_{first}'
            source += live.strips.c_words(name, cmd).replace('const ', '')
            source += f'static struct ua_plugin_private rows_{name}[] = {{' + ','.join(
                '{' + ','.join(map(str, r)) + '}' for r in rows) + '};\n'
            calls.append(f'run({rid}, {first}, {end}, {mode.upper()}, {name}, ARRAY_SIZE({name}), '
                         f'rows_{name}, ARRAY_SIZE(rows_{name}));')
    pins = sorted(digests)
    gate = csrc.source('ua_mkii_precision.h')
    gate = gate.replace('#include <ua_precision_pins.inc>', precision_pins.render(pins))
    gate = re.sub(r'(#define UA_PRECISION_TABLE_SHA256 ")[a-f0-9]{64}',
                  r'\g<1>' + sha256(b''.join(pins)).hexdigest(), gate)
    profiles = '#define UA_PRECISION_DIAGNOSTIC 1\n' + gate + profiles
    monkeypatch.setattr(khost, 'body', lambda src: profiles if src == 'ua_mkii_classic.h' else body(src))
    live.swap.run(source + r'''
enum route { MONO, STEREO, REC, MON };

static int observe(struct ua_plugin_instance q, u32 row, u32 word, u32 count, u32 value)
{
    u32 out[4]={};
    struct ua_plugin_instance read={
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_SERVICE, .handle=q.handle, .epoch=q.epoch,
        .reserved={(row<<24)|word,0,0,0,count}, .privates=(uintptr_t)out
    };
    assert(count<=ARRAY_SIZE(out));
    observed=value;
    int ret=SEND(read);
    if (!ret) {
        assert(service_addr==owned(&file_a,&q)->lease[q.n_resources+row].base+word);
        for (unsigned i=0;i<count;i++) assert(out[i]==value);
    }
    return ret;
}
static void run(u32 id, u32 first, u32 end, enum route mode, u32 *cmd, u32 nw,
                struct ua_plugin_private *rows, u32 nr)
{
    struct snd_pcm_runtime runtime[2]={};
    struct snd_pcm_substream play={&dev,0,runtime}, rec={&dev,1,runtime+1};
    const bool mic=mode==REC || mode==MON, pair=mode==STEREO;
    const unsigned ch=mode==MON, effect=mic ? 10 : 6;
    direct_session(4,&rec,&play);
    struct ua_pool_usage before[4], after[4];
    assert(!ua_pool_read_usage(host.dsp[1].pools,before));
    struct ua_plugin_instance q=lane_stage(0,id);
    q.reserved[0]=mic ? 0x00200000+ch : pair ? 0x00190018 : 0x00200018;
    q.reserved[1]=nw;
    q.reserved[2]=lower_32_bits((uintptr_t)cmd);
    q.reserved[3]=upper_32_bits((uintptr_t)cmd);
    q.n_private=nr;
    q.privates=(uintptr_t)rows;
    struct ua_plugin_instance bad=q;
    if (!mic) bad.reserved[0]=pair ? 0x001b001a : 0x00200019;
    assert(SEND(bad)==-EPERM);
    host.mkii_live_inputs=true;
    cmd[nw-1]^=1;
    assert(SEND(q)==-EPERM);
    cmd[nw-1]^=1;
    cmd[9]=2064;
    assert(SEND(q)==-EINVAL && !host.board_queries);
    cmd[9]=id;

    /* Granting the render ID alone must never suffice. */
    const u32 denied[]={0x83000000,0x80000000,0,0xd000};
    unsigned tx=host.dsp[1].tx_xacts;
    bq_table[id-0x800]=0x81000000;
    for (unsigned i=0;i<ARRAY_SIZE(denied);i++) {
        bq_table[2064-0x800]=denied[i];
        bad=q;
        assert(SEND(bad)==-EACCES && !bad.handle && bad.license_word==denied[i]);
        assert(!host.n_instances && host.board_queries==i+1 && host.dsp[1].tx_xacts==tx);
    }
    bq_table[id-0x800]=0;
    bq_table[2064-0x800]=0x82000000;
    bq_table[2075-0x800]=0;
    struct ua_plugin_instance peer=lane_stage(2,2075);
    bad=peer;
    assert(SEND(bad)==-EACCES && !bad.handle && !bad.license_word);
    bq_table[2075-0x800]=0x81000000;
    assert(!SEND(peer));
    confirm(&peer);
    unsigned queries=host.board_queries;
    assert(SEND(q)==-EBUSY && host.board_queries==queries);
    assert(!destroy(&file_a,peer.handle));
    bq_table[2075-0x800]=0;
    directory_id=0;
    struct ua_plugin_instance retry=q;
    assert(!SEND(q) && host.board_queries==queries+1 && q.license_word==0x82000000);
    struct ua_plugin_inst *in=owned(&file_a,&q);
    assert(in && in->render_id==id && in->mkii_profile->id==id && directory_id==id);
    assert(q.render_id==id && in->mkii_sequence==first && !in->mkii_chain.count);
    assert(!observe(q,effect,5,4,1));
    u32 edit[]={0x140004,(effect<<24)|12,0,first, 0x140004,(effect<<24)|27,0,first,
                0x140004,(effect<<24)|end,0,first};
    uintptr_t p=(uintptr_t)edit;
    struct ua_plugin_instance write={
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_SERVICE, .handle=q.handle, .epoch=q.epoch,
        .reserved={0,ARRAY_SIZE(edit),(u32)p,(u64)p>>32}
    };
    assert(SEND(write)==-EPERM);
    if (mic) {
        check_route(q,ch,mode==REC);
    } else {
        if (pair) {
            assert(!observe(q,0,1,2,2) && !observe(q,1,1,2,2) && !observe(q,6,1,2,2));
        }
        struct ua_plugin_instance start=checked_start(&q);
        assert(!SEND(start));
        if (pair) {
            assert(SEND(write)==-EPERM);
            assert(!observe(q,0,1,2,2) && !observe(q,6,1,2,2));
        }
    }
    bq_table[2075-0x800]=0x81000000;
    peer=lane_stage(2,2075);
    unsigned sent=nbells;
    assert(SEND(peer)==-EBUSY && host.board_queries==queries+1);
    assert(observe(q,effect,5,4,1)==-EPERM);
    edit[7]^=1;
    assert(SEND(write)==-EPERM && nbells==sent && in->mkii_sequence==first);
    edit[7]^=1;
    assert(!SEND(write) && in->mkii_sequence==first+3);
    assert(SEND(write)==-EPERM);
    assert(!observe(q,effect,12,1,first));
    assert(!destroy(&file_a,q.handle) && !host.n_instances && !host.mkii_failed);
    sent=nbells;
    assert(SEND(write)==-ENOENT && destroy(&file_a,q.handle)==-ENOENT && nbells==sent);
    bq_table[2064-0x800]=0;
    assert(SEND(retry)==-EACCES && !retry.handle && host.board_queries==queries+2);
    assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(before,after,sizeof(before)));
    stop_pcm(&rec,&play);
    ua_plugin_file_release(&file_a);
    stop_strips();
    finish();
}
int main(void)
{
''' + '\n'.join(calls) + '''
    return 0;
}
''')
