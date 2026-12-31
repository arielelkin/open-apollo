# SPDX-License-Identifier: GPL-2.0-only
"""Stereo 88RS delay, width and sequence validation on synthetic rows."""
import csrc
import test_mkii_live_insert as live


def test_paired_neve(monkeypatch):
    for key in ("neve88legst", "neve88st"):
        assert f'MODULE_INFO(mkii_{key}, "1");' in csrc.source("ua_core.c")
    live.swap.run(live.live_source(monkeypatch) + r'''
int main(void)
{
    (void)rows; (void)cmd;
    struct ua_memspec_row r[]={
        {1,10,0xffffffff,0}, {1,30,6,0}, {3,2048,0x0100000e,2},
        {3,2048,0x0100000f,2}, {3,2048,0x01000006,2}, {3,2048,0x01000007,2},
        {1,220,8,0}
    };
    struct ua_plugin_host h={.mkii_live_insert=true,.mkii_virtual=4,.mkii_record=true};
    struct ua_mkii_classic p={.id=2190,.stereo=true,.first_sequence=64};
    struct ua_plugin_inst in={.render_id=2190,.mkii_profile=&p,.mkii_sequence=64};
    u32 start[]={0x14000a,0,0xa4,0x40000000,2,2,0x22,2,0x83e,2190,
                 0x140007,0x01000000,0xc,0x40000000,2,2,256,
                 0x140004,0x01000010,0,145,0x140006,0x06000001,2,2,2,4};
    u32 taps[2], width[]={2,2}, advance=0;
    assert(ua_mkii_insert_recipe(r,ARRAY_SIZE(r),start,ARRAY_SIZE(start),&h,&p,taps));
    start[20]=200;
    assert(!ua_mkii_insert_recipe(r,ARRAY_SIZE(r),start,ARRAY_SIZE(start),&h,&p,taps));
    start[20]=145;
    start[24]=1;
    assert(!ua_mkii_insert_recipe(r,ARRAY_SIZE(r),start,ARRAY_SIZE(start),&h,&p,taps));
    assert(!ua_mkii_pair_ready(&in));
    in.started=true;
    assert(ua_mkii_pair_observe(&in,0,1,2,width) && !ua_mkii_pair_ready(&in));
    assert(ua_mkii_pair_observe(&in,6,1,2,width) && ua_mkii_pair_ready(&in));
    u32 gate[]={0x140004,0x13000007,0,64,0x14000b,0x13000014,0,0,0,0,0,0,0,0,0,
                0x140004,0x1300001c,0,64};
    assert(!ua_mkii_live_write(&p,gate,ARRAY_SIZE(gate),true,63,&advance));
    assert(ua_mkii_live_write(&p,gate,ARRAY_SIZE(gate),true,64,&advance) && advance==3);
    gate[18]++;
    assert(!ua_mkii_live_write(&p,gate,ARRAY_SIZE(gate),true,64,&advance));
    return 0;
}
''')
