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
    int lock;
    struct { bool transport_running, ax_fault_latch, dsp_service_running; int dsp_service_count; } audio;
};
static bool ua_mkii_panel_test = true;
static int scenario, writes, ticks;
static struct ua_device unit;
static bool ua_strips_live(struct ua_device *u) { return !u->host; }
static bool ua_mkii_link_ready(struct ua_device *u) { return u->host; }
static u32 ua_read(struct ua_device *u, int i) { return u->mixer_seq_wr + (scenario==7 && i); }
static int ua_mixer_write_setting_locked(struct ua_device *u, unsigned int i, u32 v, u32 mask)
{
    assert(u->lock && u->mkii_panel_used && i==2 && v==BIT(16) && mask==BIT(16));
    assert(++writes==1);
    u->mixer_val[2]|=v;
    u->mixer_mask[2]=mask;
    u->mixer_dirty=true;
    return 0;
}
static void ua_mixer_flush_settings(struct ua_device *u)
{
    assert(u->lock && u->mixer_dirty);
    if (scenario==8) return;
    u->mixer_seq_wr++;
    u->mixer_mask[2]=0;
    u->mixer_zero_pending=BIT_ULL(2);
}
static void msleep(int ms)
{
    assert(ms==20 && !unit.lock);
    ticks++;
    if (scenario!=1) unit.mixer_rb_generation++;
    if (!writes && scenario==2) unit.mixer_rb_data[3]++;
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
                   '#define UA_RB_HP2_VOLUME') + csrc.source('ua_mkii_panel.h') + r'''
static void init(void)
{
    unit=(struct ua_device){.mkii_test=true,.host=true,.mixer_rb_seen=true,.mixer_ready=true,
        .audio={.dsp_service_count=6,.dsp_service_running=true},.mixer_rb_generation=1,.mixer_seq_wr=10,.mixer_rb_data={65,0,45}};
    writes=ticks=0;
}
int main(void)
{
    for (scenario=0; scenario<=7; scenario++) {
        init();
        int rc=ua_mkii_panel_mute(&unit);
        assert((rc==0)==(scenario==0));
        assert(writes==(scenario==0 || (scenario>=3 && scenario<=6)));
        if (!scenario) assert(ticks==4 && unit.mkii_panel_published);
        if (writes) assert(ua_mkii_panel_mute(&unit)<0 && writes==1);
        assert(!unit.lock);
    }
    scenario=0;
    scenario=8; init();
    assert(ua_mkii_panel_mute(&unit)==-EAGAIN && writes==1);
    assert(!unit.mixer_mask[2] && !unit.mixer_dirty && !unit.mixer_val[2] && !unit.mkii_panel_published);
    scenario=0;
#define REFUSE(expr) do { init(); expr; assert(ua_mkii_panel_mute(&unit)<0 && !writes); } while (0)
    REFUSE(unit.mkii_test=false);
    REFUSE(unit.mkii_pcm_open=true);
    REFUSE(unit.audio.transport_running=true);
    REFUSE(unit.mixer_rb_data[38]=U32_MAX);
    REFUSE(unit.mixer_rb_data[39]=U32_MAX);
    REFUSE(unit.mixer_rb_data[0]|=BIT(9));
    REFUSE(unit.mixer_rb_data[0]|=BIT(3));
    REFUSE(unit.mixer_rb_data[0]|=BIT(24));
    REFUSE(unit.mixer_rb_data[2]|=BIT(16));
    REFUSE(unit.mixer_seq_wr=U32_MAX-2);
    REFUSE(unit.mixer_mask[19]=1);
    REFUSE(unit.mixer_dirty=true);
    REFUSE(ua_mkii_panel_test=false);
    return 0;
}
''')


def test_panel_fences():
    core = csrc.source('ua_core.c')
    probe = csrc.extract(core, 'static int ua_probe(')
    assert 'ua_mkii_duplex || mkii_capture_once || !mixer_mailbox' in probe
    assert probe.index('dev_attr_mkii_panel_mute') < probe.index('dev_attr_mkii_strips_start')
    dispatch = csrc.extract(core, 'static long ua_ioctl_dispatch(')
    assert dispatch.index('if (ua_mkii_panel_test)') < dispatch.index('switch (cmd)')
    store = csrc.extract(core, 'static ssize_t mkii_panel_mute_store(')
    assert 'CAP_SYS_ADMIN' in store and 'count != 4' in store and 'memcmp(buf, "mute", 4)' in store
