# SPDX-License-Identifier: GPL-2.0-only
"""Developer Virtual 1 gates on the fake rings. Only synthetic modules/words."""
import hashlib
import struct

import pytest

import csrc
import test_input_strips as strips
import test_plugin_catalog as catalog
import test_plugin_swap as swap


def recipe_pin(recipe):
    """Reproduce the kernel pin from the private compiler's CREATE fields."""
    a, b, c = recipe['scratch']
    modules, rows, cmd = (recipe[k] for k in ('resources', 'private_rows', 'commands'))

    def words(values):
        return struct.pack(f'<{len(values)}I', *values)

    parts = [words([recipe['render_id'], len(modules), len(rows), len(cmd), a | b << 16, c]),
             b''.join(bytes.fromhex(m) for m in modules), b''.join(map(words, rows)), words(cmd)]
    return hashlib.sha256(b''.join(hashlib.sha256(part).digest() for part in parts)).hexdigest()


@pytest.mark.parametrize('code,render_id', [(1, 2075), (10, 2067)])
def test_developer_lease(monkeypatch, code, render_id):
    # Use the host SHA implementation in place of the strip blob discriminator.
    stubs = strips.HOST_STUBS
    fake = csrc.between(stubs, 'static void sha256(', 'static int snd_card_ro_proc_new')
    monkeypatch.setattr(strips, 'HOST_STUBS', stubs.replace(fake, catalog.SHA))
    monkeypatch.setattr(swap.service, 'READ_FAKE',
                        swap.service.READ_FAKE.replace('0x12340000u + k', 'observed'))
    # Exercise the actual live publication fence with host lock stand-ins.
    core = csrc.source('ua_core.c')
    fence = r'''
static u32 observed;
#define UA_REAL_MKII_INSERT 1
#define ua_mkii_insert_check(u,r,v,c) ua_mkii_insert_ready(u,r,v)
#define UA_DIR_REC 0
#define UA_DIR_PLAY 1
static bool timer_locked, dma_locked;
static unsigned holds;
#define spin_lock_irqsave(l,f) (assert(!timer_locked), timer_locked=true, (f)=0)
#define spin_unlock_irqrestore(l,f) (assert(timer_locked), timer_locked=false, (void)(f))
#define down_read_trylock(l) (assert(!dma_locked), holds++, dma_locked=true)
#define up_read(l) (assert(dma_locked && !timer_locked), dma_locked=false)
''' + '\n'.join(csrc.extract(core, sig) for sig in (
        'void ua_mkii_release_running(', 'static const char *ua_mkii_running_failure(',
        'bool ua_mkii_insert_hold('))
    monkeypatch.setattr(swap.license, 'LIC_STUBS', swap.license.LIC_STUBS + fence + '\n')

    def fake_module(n, ident, w2, size):
        # test_plugin_license.mk
        data = struct.pack('<5I', 0x6c6c6942, ident, w2, n - 20, size)
        return hashlib.sha256(data + bytes((i * 17 + 3) & 255 for i in range(20, n))).hexdigest()

    rows = [[1, 10, 0xffffffff, 0], [1, 30, 6, 0],
            *[[3, 2048, 0x01000000 + k, 2] for k in (14, 15, 6, 7)], [1, 24, 8, 0]]
    cmd = [0x14000a, 0, 0xa4, 0x40000000, 1, 1, 0x22, 2, 0x83e, render_id,
           0x140007, 0x01000000, 0xc, 0x40000000, 1, 1, 256,
           0x140006, 0x06000001, 2, 1, 1, 4]
    if code == 10:
        rows[6:] = [[1, 26, 8, 0], [1, 14, 0x06000009, 2], [1, 2, 0x0600000a, 2],
                    [2, 2, 0x0600000b, 2], [1, 11, 0x0600000c, 0], [1, 24, 0x0600000d, 2],
                    [2, 24, 0x0600000e, 2], [1, 33, 0x0600000f, 0], [1, 66, 0x06000010, 2]]
        cmd += [0x140007, 0x0a000007, 0, 13, 0, 0x3f800000, 13,
                0x140005, 0x0d000007, 0xffffff, 12, 12]
    pin = recipe_pin(dict(render_id=render_id, scratch=[64, 32, 0], private_rows=rows, commands=cmd,
                          resources=[fake_module(64, 0xf00001, 0x02000000, 3),
                                     fake_module(60, 0xf00002, 1, 2)]))
    swap.run('static const char pin[] = "' + pin + '";\n' +
             f'enum {{ CLASS_CODE = {code}, RENDER_ID = {render_id} }};\n' +
             strips.c_words('stage_words', cmd).replace('const ', '') +
             'static struct ua_plugin_private rows[] = {' +
             ','.join('{' + ','.join(map(str, r)) + '}' for r in rows) + '};\n' + r'''
#define SEND(x) ua_plugin_ioctl_instance(&dev,&file_a,(unsigned long)&(x))
#define W(r,w,v) 0x140004, ((r)<<24)|(w), 0, v
static unsigned *transition;
static u32 published_eq[28];
static void capture_eq(void)
{
    /* Copy the published DMA page before the fake DSP consumes it. */
    const u32 *entry = slots[2][pos[2]];
    assert(target[2] == ((pos[2]+1)&1023));
    assert(entry[0] == (UA_RING_DMA_REF | ARRAY_SIZE(published_eq)));
    memcpy(published_eq,bus(entry[2],entry[3]),sizeof(published_eq));
    on_tick = NULL;
}
static void after_doorbell(void)
{
    assert(host.mkii_writing && target[2]!=pos[2] && !dma_locked && !timer_locked);
    ++*transition;
    on_tick = NULL;
}
static void live_edit(struct ua_plugin_instance *q)
{
    struct ua_plugin_inst *in = owned(&file_a,q);
    u32 optical[] = {W(6,14,8), W(6,15,0), W(6,16,0), W(6,17,0), W(6,18,0x3f800000), W(6,19,8)};
    u32 eq[28] = {W(13,7,14),0x140014,0x0d000008,0,0,0xbf800000,[24]=W(13,32,14)};
    u32 *cmd = CLASS_CODE == 10 ? eq : optical;
    unsigned n = CLASS_CODE == 10 ? ARRAY_SIZE(eq) : ARRAY_SIZE(optical);
    uintptr_t p = (uintptr_t)cmd;
    struct ua_plugin_instance edit = {
        .struct_size=sizeof(edit), .op=UA_PLUGIN_INST_SERVICE, .handle=q->handle, .epoch=q->epoch,
        .reserved={0,n,(u32)p,(u64)p>>32}
    };
    assert(in->mkii_sequence == cmd[3] && SEND(edit) == -EPERM);
    /* Simulate duplex and STOP via the PCM fields and counters. No ALSA callbacks. */
    dev.mkii_pcm_open = dev.audio.running_subs = 3;
    dev.audio.transport_gen = 1;
    dev.audio.transport_running = dev.audio.period_timer_running = dev.audio.dsp_service_running = true;
    dev.audio.clock_locked = dev.audio.clock_lock_valid = true;
    unsigned sent = nbells, before = holds, count = CLASS_CODE == 10 ? 2 : 1;
    /* Two complete EQ edits at 14 and 17, with opposite first coefficients. */
    for (unsigned i=0; i<count; i++) {
        if (CLASS_CODE == 10)
            on_tick = capture_eq;
        assert(!SEND(edit) && nbells==sent+i+1 && in->mkii_sequence==cmd[3]+3);
        assert(host.mkii_service_gen==1 && holds==before+i+1);
        if (CLASS_CODE == 10) {
            u32 expected[ARRAY_SIZE(eq)], base = in->lease[in->n_res+13].base;
            memcpy(expected,eq,sizeof(eq));
            expected[1] = base+7;
            expected[5] = base+8;
            expected[25] = base+32;
            assert(!on_tick && !memcmp(published_eq,expected,sizeof(expected)));
        }
        assert(SEND(edit)==-EPERM && nbells==sent+i+1);
        cmd[3] = cmd[n-1] = in->mkii_sequence;
        if (CLASS_CODE == 10)
            eq[8] ^= 0x80000000;
    }
    if (transition) {
        on_tick = after_doorbell;
        assert(SEND(edit)==-ESTALE && !on_tick && nbells==sent+count+1);
        assert(host.mkii_failed && !host.mkii_writing && in->mkii_sequence==cmd[3]);
        --*transition; /* Even restoring the observed counter cannot clear the failure. */
        assert(SEND(edit)==-EBUSY && nbells==sent+count+1 && in->mkii_sequence==cmd[3]);
        assert(holds==before+count+1);
    } else {
        assert(!host.mkii_failed && !host.mkii_writing);
    }
    dev.audio.transport_running = false;
    dev.mkii_pcm_open = dev.audio.running_subs = 0;
}
static void lease(bool deny, int board)
{
    setup_plain();
    plain->strip[0].kind = UA_STRIP_KIND_INPUT;
    plain->strip[0].synch = 24;
    host.mkii_insert_id = RENDER_ID;
    host.mkii_virtual = host.mkii_record = host.mkii_desktop_insert = true;
    host.mkii_classic = ua_mkii_classic_lookup(CLASS_CODE,RENDER_ID);
    struct ua_mkii_classic fixture = *host.mkii_classic;
    uintptr_t p = (uintptr_t)stage_words;
    memcpy(res[0].sha256,sha_code,32);
    memcpy(res[1].sha256,sha_data,32);
    struct ua_plugin_instance q = {
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_CREATE,
        .flags=UA_PLUGIN_CREATE_F_STAGE | UA_PLUGIN_CREATE_F_CHAIN,
        .render_id=RENDER_ID, .dsp=1, .n_resources=2, .n_private=ARRAY_SIZE(rows),
        .resources=(uintptr_t)res, .privates=(uintptr_t)rows,
        .reserved={0x00200018,ARRAY_SIZE(stage_words),(u32)p,(u64)p>>32,0x200040}
    };
    assert(SEND(q) == -EPERM); /* no production pin matches synthetic inputs */
    fixture.pin = pin;
    host.mkii_classic = &fixture;
    if (RENDER_ID == 2067) {
        for (u32 first=0;first<=2;first+=2) {
            struct ua_plugin_instance paired=q;
            paired.reserved[0]=0x00190018+(first<<16)+first;
            assert(SEND(paired)==-EPERM && !paired.handle && !host.n_instances);
        }
    }
#define ALTER(field) do { field ^= 1; assert(SEND(q) == -EPERM); field ^= 1; } while (0)
    ALTER(stage_words[22]); /* tap bit 2 alone isn't the full word */
    ALTER(rows[6].dwords);
    ALTER(q.reserved[4]);
    ALTER(q.reserved[5]);
    ALTER(res[1].sha256[0]);
    assert(!host.board_queries);
    struct ua_plugin_instance retry = q;
    bq_table[RENDER_ID - 0x800] = deny ? 1 : 0x81000000;
    if (board != BQ_OK) {
        struct ua_board_query query = {.struct_size=sizeof(query)};
        bq_mode = board;
        assert(ua_plugin_ioctl_board_query(&dev,(unsigned long)&query) ==
               (board == BQ_SILENT ? -ETIMEDOUT : -EPROTO));
        assert(host.board_query_failures == 1 && !host.admitted && !host.refused);
        if (board == BQ_SILENT) { /* late DMA completion cannot reopen admission */
            const u32 late[770] = {};
            reply_on(0,late,770);
        }
        bq_mode = BQ_OK;
        assert(SEND(q) == -EBUSY && !uploads());
    } else if (deny) {
        assert(SEND(q) == -EACCES && !uploads());
    } else {
        struct ua_pool_usage before[UA_POOLS], after[UA_POOLS];
        assert(!ua_pool_read_usage(host.dsp[1].pools,before));
        assert(!SEND(q) && uploads() == 2);
        u32 value;
        struct ua_plugin_instance start = {
            .struct_size=sizeof(q), .op=UA_PLUGIN_INST_START, .handle=q.handle, .epoch=q.epoch
        };
        struct ua_plugin_instance read = {
            .struct_size=sizeof(q), .op=UA_PLUGIN_INST_SERVICE, .handle=q.handle, .epoch=q.epoch,
            .reserved={0x02000000,0,0,0,1}, .privates=(uintptr_t)&value
        };
        assert(SEND(read) == -EPERM); /* carrier delay */
        const u32 addresses[] = {7,9,0x01000004,0x06000004}, expected[] = {0x83e,RENDER_ID,0,4};
        for (unsigned i=0; i<4; i++) {
            assert(SEND(start) == -EPERM);
            read.reserved[0] = addresses[i];
            observed = expected[i];
            assert(!SEND(read) && value == observed);
        }
        assert(!SEND(start));
        live_edit(&q);
        assert(!destroy(&file_a,q.handle));
        assert(!ua_pool_read_usage(host.dsp[1].pools,after));
        assert(host.dsp[1].releases == 2 && !memcmp(before,after,sizeof(before)));
    }
    assert(SEND(retry) == -EBUSY && host.board_queries == 1 && !host.n_instances);
    cleanup_plain();
}
static void fet(void)
{
    /* Native order of the scalar commands around three array writes. */
    const u8 offsets[] = {59,138,69,70,73,74,75,76,77,78,143,144,145,146,160,161,147,148,
        153,154,155,156,157,79,80,81,71,72,60,130,131,51,62,63,64,65,66,170,171,158,159,67,68,163,172,61,133};
    u32 bank[500] = {}, n=0, delta;
    for (unsigned i=0; i<ARRAY_SIZE(offsets); i++) {
        if (i == 28) {
            bank[n]=0x140008; bank[n+1]=9<<24; n+=8;
            bank[n]=0x140021; bank[n+1]=0x06000052; n+=33;
            bank[n]=0x140015; bank[n+1]=0x06000070; n+=21;
        }
        bank[n]=0x140004; bank[n+1]=0x06000000 + offsets[i];
        switch (offsets[i]) {
        case 59: case 133: bank[n+3]=12; break;
        case 160: bank[n+3]=64; break;
        case 161: bank[n+3]=0x3c800000; break;
        case 157: bank[n+3]=3; break;
        case 51: bank[n+3]=1; break;
        case 61: bank[n+3]=0x3f800000; break;
        }
        n+=4;
    }
    assert(n==250);
    memcpy(bank+n,bank,n*sizeof(*bank));
    bank[253]=bank[499]=13;
    for (unsigned code=6; code<=7; code++) {
        const struct ua_mkii_classic *p=ua_mkii_classic_lookup(code,2120);
        const unsigned fixed[] = {59,63,91,115,119,189,245,249,253,499};
        assert(ua_classic_write(p,bank,250,true,12,&delta) && delta==3);
        assert(ua_classic_write(p,bank,500,true,12,&delta) && delta==6);
        for (unsigned i=0; i<ARRAY_SIZE(fixed); i++) {
            bank[fixed[i]]^=1;
            assert(!ua_classic_write(p,bank,500,true,12,&delta));
            bank[fixed[i]]^=1;
        }
    }
}
static void grid_checks(void)
{
    struct ua_mkii_classic p = {.id = 2153};
    u32 delta = 0, air[] = {0x140008, 0x0d000019, 0, 0, 0, 0, 0, 0, W(13,35,0x3f800000)};
    u32 helios[] = {W(13,7,24), 0x14001a, 0x0d000008, 0, [30]=W(13,40,24),
                    W(10,7,25), W(10,8,0), W(10,9,0x3f800000), W(10,10,25)};
    u32 eqp[] = {W(13,7,42), 0x140017, 0x0d00001c, 0, 0, 0x3f800000, [27]=W(13,54,42)};
    u32 tube[] = {W(10,7,68), W(10,10,0x409665a5), W(10,8,0), W(10,9,0), W(10,20,68)};
    u32 inflate[] = {W(7,7,2), W(7,9,0), W(7,13,0), W(7,12,0), W(7,10,0x3f800000),
                     W(7,11,0x3f800000), W(7,15,0), W(7,14,0), W(7,8,0), W(7,16,2)};
    u32 raw[] = {W(14,7,14), W(14,8,0), W(14,10,14), W(17,7,15), W(17,8,0), W(17,10,15)};
    u32 solo[] = {0x140007, 0x0d00000b, 0, 0, 0, 0, 0x3f800000};
#define GRID(c,s) ua_classic_write(&p,c,ARRAY_SIZE(c),true,s,&delta)
    assert(!ua_mkii_classic_lookup(21,p.id) && GRID(air,1) && !delta);
    air[2] = 1;
    assert(!GRID(air,1));
    assert(ua_classic_read(&p,13,25,13,true,true) && !ua_classic_read(&p,13,25,12,true,true));
    p.id = 2077;
    assert(GRID(helios,24) && delta == 6 && !GRID(helios,25));
    helios[9] = 0x40000000;
    assert(!GRID(helios,24));
    helios[9] = 0;
    helios[49] = 24;
    assert(!GRID(helios,24));
    p.id = 2076;
    assert(GRID(eqp,42) && delta == 3 && !GRID(eqp,43));
    eqp[8] = 0;
    assert(!GRID(eqp,42));
    eqp[5] = 0x0d000008;
    assert(GRID(eqp,42));
    eqp[12] = 0xff800000;
    assert(!GRID(eqp,42));
    p.id = 2122;
    assert(GRID(tube,68) && delta == 3 && !GRID(tube,69));
    tube[7] ^= 1;
    assert(!GRID(tube,68));
    assert(ua_classic_read(&p,6,349,16,false,false) && !ua_classic_read(&p,6,349,16,true,true));
    assert(ua_classic_read(&p,6,340,16,true,true) && !ua_classic_read(&p,6,340,16,false,false));
    p.id = 2121;
    assert(GRID(inflate,2) && delta == 3 && !GRID(inflate,5));
    inflate[7] = 1;
    assert(!GRID(inflate,2));
    p.id = 2204;
    assert(!GRID(inflate,2) && !ua_classic_read(&p,7,7,10,true,true));
    assert(ua_classic_read(&p,7,39,12,true,true) && !ua_classic_read(&p,7,39,13,true,true));
    assert(ua_classic_read(&p,6,905,16,false,false) && !ua_classic_read(&p,6,905,16,true,true));
    p.id = 2169;
    assert(GRID(raw,14) && delta == 9 && !GRID(raw,6));
    raw[19] = 1;
    assert(!GRID(raw,14));
    raw[7] = 1;
    raw[15] = 14;
    assert(!GRID(raw,14));
    p.id = 2226;
    assert(GRID(solo,1) && !delta);
    solo[4] = 0x3f800000;
    assert(!GRID(solo,1));
    assert(ua_classic_read(&p,13,11,4,true,true) && !ua_classic_read(&p,14,11,4,true,true));
    assert(ua_classic_read(&p,14,128,4,false,false) && !ua_classic_read(&p,14,128,4,true,true));
    u32 resonance[] = {W(6,44,0)};
    u32 se[] = {W(10,7,21), W(10,8,0x3f800000), W(10,9,0x3f800000), W(10,11,21),
                W(7,7,22), W(7,10,0x3f800000), W(7,8,0), W(7,9,0), W(7,11,0x3f800000),
                W(7,12,0), W(7,13,0), W(7,14,0), W(7,15,0), W(7,16,0x3f800000),
                W(7,17,0), W(7,18,22), W(6,44,0)};
    u32 rate[] = {W(6,69,0), W(6,73,0), W(6,69,0), W(6,73,0)};
    u32 mode[] = {W(6,343,0), W(6,344,3), W(6,78,0), W(6,79,0x3f800000), W(6,346,0x3f800000)};
    p.id = 2091;
    assert(GRID(resonance,21) && !delta && !GRID(se,21));
    assert(ua_classic_read(&p,13,3,3,false,false));
    p.moog_se = true;
    assert(!ua_classic_read(&p,13,3,3,false,false));
    assert(!GRID(resonance,21) && GRID(se,21) && delta == 6 && !GRID(se,22));
    se[67] = 0x40866666;
    assert(!GRID(se,21));
    se[59] = 0x3a5a399a;
    assert(GRID(se,21));
    se[63]--;
    assert(!GRID(se,21));
    p.moog_se = false;
    p.id = 2222;
    assert(!GRID(resonance,1) && GRID(rate,1) && !delta);
    rate[11]++;
    assert(!GRID(rate,1));
    assert(GRID(mode,1) && !delta);
    mode[7] = 2;
    assert(!GRID(mode,1));
    assert(ua_classic_read(&p,6,341,4,true,true) && !ua_classic_read(&p,6,341,3,true,true));
    p.id = 2064;
    const struct ua_classic_span cs1_cold[] = {
        {6,5,4}, {6,77,1}, {6,80,8}, {6,151,4}, {6,181,4}, {6,201,2}, {6,208,2},
        {21,3,3}, {21,7,16}, {21,23,9},
    };
    for (unsigned i=0; i<ARRAY_SIZE(cs1_cold); i++) {
        struct ua_classic_span s = cs1_cold[i];
        assert(ua_classic_read(&p,s.row,s.word,s.count,false,false));
        assert(!ua_classic_read(&p,s.row,s.word-1,s.count,false,false));
        assert(!ua_classic_read(&p,s.row,s.word+1,s.count,false,false));
        if (s.count > 1)
            assert(!ua_classic_read(&p,s.row,s.word,s.count-1,false,false));
        assert(!ua_classic_read(&p,s.row,s.word,s.count+1,false,false));
        assert(!ua_classic_read(&p,s.row,s.word,s.count,false,true));
        assert(!ua_classic_read(&p,s.row,s.word,s.count,true,true));
    }
    u32 mix[] = {W(6,105,28), 0x140007, 0x06000074, 0, 0, 0, 0, 0,
                 W(6,120,0x3f800000), W(6,121,0), W(6,122,28)};
    assert(GRID(mix,28) && delta == 3 && !GRID(mix,29));
    mix[14] = 0;
    assert(!GRID(mix,28));
    assert(ua_classic_read(&p,6,127,3,true,true) && !ua_classic_read(&p,6,127,4,true,true));
    p.id = 2066;
    u32 levels[] = {W(6,16,397), 0x140007, 0x060000a3, [11]=W(6,167,397),
                    W(6,16,398), 0x140007, 0x0600009b, [26]=W(6,167,398),
                    W(6,16,399), 0x140007, 0x0600009f, [41]=W(6,167,399)};
    assert(GRID(levels,397) && delta == 9 && !GRID(levels,398));
    levels[29] = 397;
    assert(!GRID(levels,397));
    assert(ua_classic_read(&p,6,405,8,true,true) && !ua_classic_read(&p,6,405,9,true,true));
#undef GRID
}
static void eqp(void)
{
    const struct ua_mkii_classic *p = ua_mkii_classic_lookup(10,2067);
    assert(p && p->first_sequence == 14 && !ua_mkii_classic_lookup(0,2067));
    assert(!ua_mkii_classic_lookup(10,2054) && !ua_mkii_classic_lookup(1,2067));
    const u8 init[][3] = {{6,19,4},{6,24,2},{10,3,1},{10,7,4},{13,3,1},{13,7,16},{13,23,8},{13,32,1}};
    for (unsigned i=0; i<ARRAY_SIZE(init); i++) {
        u32 row=init[i][0], word=init[i][1], count=init[i][2];
        assert(ua_classic_read(p,row,word,count,false,false));
        assert(!ua_classic_read(p,row,word,count+1,false,false));
        assert(!ua_classic_read(p,row,word,count,false,true));
    }
    assert(!ua_classic_read(p,13,23,2,false,false));
    assert(!ua_classic_read(p,13,23,8,true,true));
    assert(!ua_classic_read(p,6,45,1,true,true));
    assert(!ua_classic_read(p,14,7,16,true,true));
    assert(ua_classic_read(p,10,7,4,true,true) && ua_classic_read(p,13,7,16,true,true));
    assert(ua_classic_read(p,13,23,2,true,true) && ua_classic_read(p,13,32,1,true,true));
    u32 delta, bank[28] = {W(13,7,14),0x140014,0x0d000008,0,0,0xbf800000,
                           [23]=0x3f800000,[24]=W(13,32,14)};
    u32 power[] = {W(10,7,14),W(10,8,0x3f800000),W(10,9,0),W(10,10,14)};
    assert(ua_mkii_pultec_write(power,16,14) && !ua_classic_write(p,power,16,true,14,&delta));
    assert(!ua_classic_write(p,bank,28,false,14,&delta));
    assert(ua_classic_write(p,bank,28,true,14,&delta) && delta == 3);
    assert(!ua_classic_write(p,bank,28,true,17,&delta));
    for (unsigned i=0; i<ARRAY_SIZE(bank); i++) {
        u32 save = bank[i];
        bank[i] = i >= 8 && i < 24 ? 0x3f800001 : save ^ 1;
        assert(!ua_classic_write(p,bank,28,true,14,&delta));
        bank[i] = save;
    }
}
static void batches(void)
{
    const struct ua_mkii_classic *p = ua_mkii_classic_lookup(1,2075);
    u32 delta, cmd[] = {W(6,14,8), W(6,15,0), W(6,16,0), W(6,17,0),
                        W(6,18,0x3f800000), W(6,19,8)};
#define WRITE(c) ua_classic_write(p,c,ARRAY_SIZE(c),true,p->first_sequence,&delta)
    assert(WRITE(cmd) && delta == 3);
    assert(!ua_classic_write(p,cmd,24,false,8,&delta));
    assert(!ua_classic_write(p,cmd,24,true,11,&delta));
    assert(!ua_classic_write(p,cmd,20,true,8,&delta));
    for (unsigned i=0; i<24; i++) {
        u32 before = cmd[i];
        cmd[i] = i%4 == 3 ? 0x7fc00000 : before ^ 1;
        assert(!WRITE(cmd));
        cmd[i] = before;
    }
    cmd[3] = cmd[23] = 0x7f7fffff;
    assert(ua_classic_write(p,cmd,24,true,cmd[3],&delta));
    cmd[3] = cmd[23] = 0x7f800000;
    assert(!ua_classic_write(p,cmd,24,true,cmd[3],&delta));
    p = ua_mkii_classic_lookup(2,2130);
    u32 mode[] = {W(9,7,1),0x140005,0x0900001d,0,0x3f800000,0,W(9,40,1)};
    assert(WRITE(mode) && !WRITE(cmd));
    u32 peak[43] = {W(9,7,1), W(9,26,0), W(9,27,0), W(9,28,p->peak_tag), W(9,32,1),
                    0x140013,0x0900000a,[39]=W(9,40,1)};
    u32 gain[] = {W(9,7,1), W(9,31,1), W(9,40,1)};
    u32 emphasis[18] = {W(9,7,1), 0x14000a,0x09000021,[14]=W(9,40,1)};
    assert(WRITE(peak) && WRITE(gain) && WRITE(emphasis));
    peak[15]^=1; gain[7]=0x7f800000; emphasis[5]++;
    assert(!WRITE(peak) && !WRITE(gain) && !WRITE(emphasis));
    assert(strcmp(p->pin,ua_mkii_classic_lookup(3,2130)->pin));
    p = ua_mkii_classic_lookup(4,2130);
    assert(!WRITE(mode) && !ua_classic_read(p,9,29,2,true,true));
    p = ua_mkii_classic_lookup(5,2070);
    u32 attack[] = {W(6,51,0x3e800000)};
    assert(WRITE(attack) && !delta);
    attack[0]^=0x10000;
    assert(!WRITE(attack));
    attack[0]^=0x10000;
    attack[3] = 0x7f800000;
    assert(!WRITE(attack));
    u32 ratio[103] = {W(6,51,1), W(6,50,1), W(6,54,1), W(6,55,1), W(6,52,3),
                      W(6,12,14), W(6,13,1), W(6,14,1), W(6,15,0), W(6,17,14),
                      [80]=0x140013,0x0600001e,[99]=W(6,46,15)};
    for (unsigned i=0; i<10; i++) {
        ratio[40+4*i] = 0x140004;
        ratio[41+4*i] = 0x06000014 + i;
    }
    ratio[43] = 15;
    assert(ua_classic_write(p,ratio+8,32,true,14,&delta) && delta==3);
    assert(WRITE(ratio) && delta == 6);
    ratio[43] = ratio[102] = 14;
    assert(!WRITE(ratio)); /* second bank needs a fresh sequence */
    assert(!ua_mkii_classic_lookup(8,2120) && !ua_mkii_classic_lookup(6,2130));
    assert(!ua_mkii_classic_lookup(0,0) && !ua_mkii_classic_lookup(999,2075));
    assert(strcmp(ua_mkii_classic_lookup(6,2120)->pin,ua_mkii_classic_lookup(7,2120)->pin));
    p = ua_mkii_classic_lookup(9,2181);
    assert(ua_classic_read(p,33,633954,1,true,true));
    assert(!ua_classic_read(p,33,633954 & 0xffff,1,true,true));
    for (u32 seq=23; seq<=32; seq+=3) {
        bool live=seq>=29;
        u32 a=seq==26 ? 0x3f800000 : seq==32 ? 0 : 0x3f6c0535;
        u32 b=seq==26 ? 0 : seq==32 ? 0x3f800000 : 0x3ec64bf8;
        u32 mix[] = {W(33,1,seq), W(33,9,seq), W(33,18,a), W(33,20,a),
                     W(33,19,b), W(33,21,b), W(33,26,seq), W(33,633954,seq)};
        assert(ua_classic_write(p,mix,32,live,seq,&delta) && delta==3);
        assert(!ua_classic_write(p,mix,32,!live,seq,&delta));
        mix[11]^=1;
        assert(!ua_classic_write(p,mix,32,live,seq,&delta));
    }
    u32 cut[] = {W(33,6,1)};
    assert(ua_classic_write(p,cut,4,true,35,&delta) && !delta);
    cut[0]++;
    assert(!ua_classic_write(p,cut,4,true,35,&delta));
    u32 tone[40] = {W(6,87,0), W(33,1,35), W(33,27,35), 0x140014,0x2100001c,
                    [18]=0x3fc00000,[32]=W(33,45,35), W(33,633954,35)};
    assert(ua_classic_write(p,tone,40,true,35,&delta) && delta == 3);
    tone[18]++;
    assert(!ua_classic_write(p,tone,40,true,35,&delta));
    tone[18]--;
    tone[37] &= 0xff00ffff;
    assert(!ua_classic_write(p,tone,40,true,35,&delta));
    u32 decay[] = {W(33,4,0x3f000000), W(33,5,0x3f000000)};
    assert(ua_classic_write(p,decay,8,true,35,&delta) && !delta);
    decay[7]++;
    assert(!ua_classic_write(p,decay,8,true,35,&delta));
    u32 delay[] = {W(19,2,12000), W(20,2,12000)};
    assert(!WRITE(delay)); /* not calibrated */
    assert(ua_classic_write(p,delay,8,true,35,&delta) && !delta);
    delay[3] = delay[7] = 12001;
    assert(!ua_classic_write(p,delay,8,true,35,&delta));
}
int main(void)
{
    fet();
    eqp();
    grid_checks();
    batches();
    lease(true,BQ_OK);
    for (int board=BQ_BAD_HEADER; board<=BQ_SILENT; board++)
        lease(false,board);
    /* First close cleanly, then inject one transition after publication per lease. */
    unsigned *fields[] = {NULL, &dev.audio.mkii_stops, &dev.audio.transport_gen, &dev.audio.clock_lock_changes};
    for (unsigned i=0; i<ARRAY_SIZE(fields); i++) {
        transition = fields[i];
        lease(false,BQ_OK);
    }
    return 0;
}
''')
