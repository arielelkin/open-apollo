# SPDX-License-Identifier: GPL-2.0-only
"""Isolated test of the actual one-shot mute and verification loop."""
import csrc


def test_isolated_monitor_mute():
    csrc.build_and_run(r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <errno.h>
#include <string.h>
typedef uint32_t u32;
typedef uint64_t u64;
#define U32_MAX UINT32_MAX
#define READ_ONCE(x) (x)
#define BIT_ULL(n) (1ull << (n))
#define jiffies 0ul
#define msecs_to_jiffies(n) (n)
#define time_after_eq(a,b) ((a)>=(b))
#define BIT(n) (1u << (n))
#define UA_MIXER_BATCH_COUNT 38
#define UA_PREAMP_GAIN_MIN_DB 10
#define UA_REG_MIXER_SEQ_WR 0
#define UA_REG_MIXER_SEQ_RD 1
#define mutex_lock(p) assert(++*(p)==1)
#define mutex_unlock(p) assert(--*(p)==0)
struct ua_device {
    u32 mixer_rb_data[40], mixer_seq_wr, mixer_mask[38];
    u64 mixer_rb_generation;
    bool mkii_test, mkii_pcm_open, mkii_capture_used, mixer_ready;
    bool mixer_rb_seen, host, mixer_dirty, mkii_panel_used, mkii_panel_published;
    u32 mixer_val[38], mixer_zero_pending;
    struct { bool unmuted_at_zero; u32 resume_level; } mkii_monitor;
    int lock;
    struct { bool transport_running, ax_fault_latch, dsp_service_running; int dsp_service_count;
        struct { bool custom, unison_owned; } preamp[2]; } audio;
};
static bool ua_mkii_panel_test = true;
static unsigned int mkii_controls;
static bool mkii_source_switch;
static bool mkii_preamp_edits, mkii_mic_controls, mkii_mic_gain;
static bool mkii_monitor_test;
#define signal_pending(task) 0
#define ua_mkii_hold_running(u,f) (assert(0), false)
#define ua_mkii_release_running(u,f) ((void)(f), assert(0))
static int scenario, writes, ticks, bus_writes, late, clock_reads;
static bool mixer_mailbox;
#define dev_dbg(...) ((void)0)
#define NSEC_PER_SEC 1000000000L
#define EXPIRES (15ULL*NSEC_PER_SEC)
static u64 ktime_get_boottime_ns(void)
{
    clock_reads++;
    if (late || (scenario==10 && ticks) || (scenario==11 && writes)) return EXPIRES;
    return 0;
}
static struct ua_device unit;
static bool ua_strips_live(struct ua_device *u) { return !u->host; }
static int ua_strips_mkii_monitor(struct ua_device *u) { (void)u; assert(0); }
static bool ua_mkii_link_ready(struct ua_device *u) { return u->host; }
static u32 ua_read(struct ua_device *u, int i) {
    if (scenario==12 && writes && i==UA_REG_MIXER_SEQ_RD) late=1;
    return u->mixer_seq_wr + ((scenario==7 || (scenario==8 && writes)) && i);
}
static int ua_mixer_write_setting_locked(struct ua_device *u, unsigned int i, u32 v, u32 mask)
{
    assert(u->lock && u->mkii_panel_used && i==2 && v==BIT(16) && mask==BIT(16));
    assert(++writes==1);
    u->mixer_val[2]|=v;
    u->mixer_mask[2]=mask;
    u->mixer_dirty=true;
    return 0;
}
static u32 ua_mixer_setting_reg(int i) { return 100+i*8; }
static void ua_write(struct ua_device *u, u32 reg, u32 value) {
    assert(u->lock);
    if (reg==UA_REG_MIXER_SEQ_WR) assert(value==u->mixer_seq_wr);
    else if (reg==116) assert(!value);
    else assert(reg==120 && value==(u->mixer_zero_pending ? 0u : 0x10001u));
    bus_writes++;
}
''' + csrc.extract(csrc.source('ua_core.c'), 'bool ua_mkii_desktop(') + csrc.extract(
    csrc.source('ua_core.c'), 'bool ua_mkii_relay_profile(') + csrc.extract(
    csrc.source('ua_core.c'), 'static void ua_mixer_flush_before(') + csrc.extract(
    csrc.source('ua_core.c'), 'void ua_mixer_flush_settings(') + r'''
static void msleep(int ms)
{
    assert(ms==20 && !unit.lock);
    ticks++;
    if (scenario!=1) unit.mixer_rb_generation++;
    if (!writes && scenario==2) unit.mixer_rb_data[3]++;
    if (!writes && scenario==9) unit.mixer_rb_data[2]|=1;
    if (writes && scenario!=3 && unit.mixer_dirty) {
        unit.mixer_seq_wr++;
        if (unit.mixer_zero_pending) {
            unit.mixer_dirty=false; unit.mixer_zero_pending=0;
            if (scenario==4) unit.mixer_seq_wr++;
            if (scenario!=5) unit.mixer_rb_data[2]|=BIT(16);
            if (scenario==6) unit.mixer_rb_data[2]^=1;
        } else unit.mixer_zero_pending=true;
    }
}
''' + csrc.between(csrc.source('ua_apollo.h'), '#define UA_RB_PREAMP_MICLINE',
                   '#define UA_RB_HP2_VOLUME') + csrc.extract(csrc.source('ua_apollo.h'),
                   'static inline int ua_preamp_gain_db_from_code(') + csrc.source('ua_mkii_panel.h') + r'''
static void init(void)
{
    unit=(struct ua_device){.mkii_test=true,.host=true,.mixer_rb_seen=true,.mixer_ready=true,
        .audio={.dsp_service_count=6,.dsp_service_running=true},.mixer_rb_generation=1,.mixer_seq_wr=10,
        .mixer_rb_data={65|BIT(27),0,148<<8,30|(31<<6)}};
    writes=ticks=bus_writes=late=clock_reads=0;
}
int main(void)
{
    u64 deadline;
    assert(!ua_mkii_mute_deadline("mute 0000000000abc123", 21, &deadline));
    assert(deadline==0xabc123);
    assert(ua_mkii_mute_deadline("mute", 4, &deadline)==-EINVAL);
    assert(ua_mkii_mute_deadline("mute 0000000000abc12Z", 21, &deadline)==-EINVAL);
    assert(ua_mkii_mute_deadline("mute 0000000000abc123!", 22, &deadline)==-EINVAL);
    assert(ua_mkii_mute_deadline("play 0000000000abc123", 21, &deadline)==-EINVAL);
    init();
    assert(ua_mkii_panel_mute(&unit, 0)==-ETIMEDOUT && !writes);
    assert(ua_mkii_panel_mute(&unit, EXPIRES+1)==-ETIMEDOUT && !writes);
    scenario=10; init();
    assert(ua_mkii_panel_mute(&unit, EXPIRES)==-ETIMEDOUT && !writes);
    scenario=11; init();
    assert(ua_mkii_panel_mute(&unit, EXPIRES)==-ETIMEDOUT && writes==1);
    assert(!unit.mkii_panel_published && unit.mkii_panel_used && unit.mixer_seq_wr==10);
    assert(!unit.mixer_mask[2] && !unit.mixer_dirty && !unit.mixer_val[2]);
    scenario=12; init();
    assert(ua_mkii_panel_mute(&unit, EXPIRES)==-EAGAIN && writes==1 && late);
    assert(!bus_writes && !unit.mkii_panel_published && unit.mkii_panel_used);
    assert(!unit.mixer_mask[2] && !unit.mixer_dirty && !unit.mixer_val[2]);
    for (scenario=0; scenario<=7; scenario++) {
        init();
        int rc=ua_mkii_panel_mute(&unit, EXPIRES);
        assert((rc==0)==(scenario==0));
        assert(writes==(scenario==0 || (scenario>=3 && scenario<=6)));
        if (!scenario) assert(ticks==4 && unit.mkii_panel_published);
        if (writes) assert(ua_mkii_panel_mute(&unit, EXPIRES)<0 && writes==1);
        assert(!unit.lock);
    }
    scenario=9; init();
    assert(ua_mkii_panel_mute(&unit, EXPIRES)==-EPERM && !writes);
    scenario=8; init();
    assert(ua_mkii_panel_mute(&unit, EXPIRES)==-EAGAIN && writes==1);
    assert(!unit.mixer_mask[2] && !unit.mixer_dirty && !unit.mixer_val[2] && !unit.mkii_panel_published);
    scenario=0;
#define REFUSE(expr) do { init(); expr; assert(ua_mkii_panel_mute(&unit, EXPIRES)<0 && !writes); } while (0)
    REFUSE(unit.mkii_test=false);
    REFUSE(unit.mkii_pcm_open=true);
    REFUSE(unit.audio.transport_running=true);
    REFUSE(unit.mixer_rb_data[38]=U32_MAX);
    REFUSE(unit.mixer_rb_data[39]=U32_MAX);
    REFUSE(unit.mixer_rb_data[0]|=BIT(9));
    REFUSE(unit.mixer_rb_data[0]|=BIT(3));
    REFUSE(unit.mixer_rb_data[0]|=BIT(24));
    REFUSE(unit.mixer_rb_data[2]|=BIT(16));
    REFUSE(unit.mixer_rb_data[2]|=1);
    REFUSE(unit.mixer_rb_data[2]|=BIT(17));
    REFUSE(unit.mixer_rb_data[2]|=BIT(31));
    REFUSE(unit.mixer_rb_data[2]=193<<8);
    REFUSE(unit.mixer_rb_data[0]&=~BIT(27));
    REFUSE(unit.mixer_rb_data[0]|=BIT(26));
    REFUSE(unit.mixer_rb_data[6]|=BIT(8));
    REFUSE(unit.mixer_rb_data[0]|=BIT(2));
    REFUSE(unit.mixer_rb_data[0]|=BIT(8));
    REFUSE(unit.mixer_rb_data[3]=18|(31<<6));
    REFUSE(unit.mixer_rb_data[3]=30|(39<<6));
    REFUSE(unit.mixer_seq_wr=U32_MAX-2);
    REFUSE(unit.mixer_mask[19]=1);
    REFUSE(unit.mixer_dirty=true);
    REFUSE(ua_mkii_panel_test=false);
    /* Ordinary mailbox and persistent mode retain their old behaviour.
     * Neither path consults the QA clock. */
    for (int mailbox=0; mailbox<=1; mailbox++) {
        init();
        mixer_mailbox=mailbox;
        unit.lock=1;
        unit.mixer_dirty=true;
        unit.mixer_mask[2]=unit.mixer_val[2]=BIT(16);
        ua_mixer_flush_settings(&unit);
        assert(bus_writes==3 && !clock_reads && unit.mixer_seq_wr==11);
        assert(unit.mixer_dirty==mixer_mailbox);
        assert(unit.mixer_mask[2]==(mailbox ? 0u : BIT(16)));
        ua_mixer_flush_settings(&unit);
        assert(bus_writes==(mailbox ? 6 : 3) && !clock_reads && !unit.mixer_dirty);
    }
    return 0;
}
''')


def test_panel_fences():
    core = csrc.source('ua_core.c')
    probe = csrc.extract(core, 'static int ua_probe(')
    assert probe.index('dev_attr_mkii_panel_mute') < probe.index('dev_attr_mkii_strips_start')
    dispatch = csrc.extract(core, 'static long ua_ioctl_dispatch(')
    assert dispatch.index('if (ua_mkii_panel_test || mkii_monitor_test ||') < dispatch.index('switch (cmd)')
    assert '(mkii_controls && !(ua->mkii_test && mkii_desktop_insert))' in dispatch
    store = csrc.extract(core, 'static ssize_t mkii_panel_mute_store(')
    assert 'CAP_SYS_ADMIN' in store and 'ua_mkii_mute_deadline(buf, count, &expires)' in store
