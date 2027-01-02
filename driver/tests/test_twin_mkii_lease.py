# SPDX-License-Identifier: GPL-2.0-only
"""DUO direct lease with deterministic BOOTTIME and delayed work delivery."""
import csrc
from test_mmio_shutdown_gate import accessors


def test_lease():
    hdr, audio = csrc.source('ua_apollo.h'), csrc.source('ua_audio.c')
    lease = csrc.extract(hdr, 'struct ua_mkii_lease {')
    send = csrc.source('ua_mkii_send.h')
    checks = '\n'.join((
        accessors(), csrc.extract(hdr, 'static inline bool ua_mkii_present('),
        csrc.extract(audio, 'static bool ua_mkii_check_transport('),
        csrc.extract(audio, 'bool ua_mkii_running_transport('),
        csrc.extract(send, 'static bool ua_mkii_send_transport('),
        csrc.extract(audio, 'static snd_pcm_uframes_t ua_pcm_pointer('),
        csrc.extract(audio, 'static void ua_period_check('),
        csrc.extract(csrc.source('ua_core.c'), 'static int __maybe_unused ua_suspend('),
    ))
    csrc.build_and_run(r'''
#include <assert.h>
#include <errno.h>
#include <stddef.h>
#include <stdbool.h>
typedef unsigned long long u64;
#define NSEC_PER_SEC 1000000000L
#define KERNEL_VERSION(a,b,c) 1
#define LINUX_VERSION_CODE 1
#define HRTIMER_MODE_ABS_SOFT 3
#define CLOCK_BOOTTIME 7
enum hrtimer_restart { HRTIMER_NORESTART };
struct hrtimer {
    u64 at;
    enum hrtimer_restart (*fire)(struct hrtimer *);
};
struct work_struct { void (*run)(struct work_struct *); bool pending; };
struct pid { int nr, refs; };
''' + lease + r''';
typedef unsigned int u32;
typedef unsigned long snd_pcm_uframes_t;
struct snd_pcm_runtime { unsigned int buffer_size, period_size; };
struct snd_pcm_substream { struct snd_pcm_runtime *runtime; int stream; };
struct device { int dummy; };
struct pci_dev { struct device dev; };
struct ua_audio {
    unsigned long irq_subs, running_subs, last_play_period_pos, last_rec_period_pos;
    bool mkii_play_ready, mkii_play_stopped, mkii_first_poll[2];
    unsigned int mkii_start, mkii_shift[2];
    struct { int stops, elapsed[2][2]; } pstats;
    int timer_lock;
    bool connected, transport_running, dsp_service_running, ax_fault_latch, mkii_mute_stopped;
    unsigned int transport_gen;
};
struct host { int mutex; };
struct ua_device {
    struct ua_mkii_lease lease;
    struct ua_audio audio;
    struct host *host;
    int lock, ioctl_sem;
    bool shutdown, removed, mkii_pcm_failed, dsps_connected, mkii_duplex;
    unsigned char *regs;
    struct pci_dev *pdev;
};
static struct pid one = {17, 0}, reused = {17, 0}, *issuing_tgid = &one;
static struct ua_device u;
static struct host h;
static bool mkii_direct = true;
static u64 now, budget;
static int calls, result, queued, errors;
#define container_of(p,t,m) ((t *)((char *)(p) - offsetof(t,m)))
#define min(a,b) ((a) < (b) ? (a) : (b))
#define task_tgid(t) issuing_tgid
#define get_pid(p) (assert(!(p)->refs++), (p))
#define put_pid(p) assert(--(p)->refs == 0)
#define ktime_get_boottime_ns() now
#define ns_to_ktime(t) (t)
#define READ_ONCE(v) (v)
#define atomic_read(p) (*(p))
#define dev_err(...) (++errors)
#define spin_lock_irqsave(l,f) do { (f) = 0; assert(!(*(l))++); } while (0)
#define spin_unlock_irqrestore(l,f) do { (void)(f); assert(!--*(l)); } while (0)
#define down_read(l) assert(!(*(l))++ && !u.lock && !h.mutex && !u.audio.timer_lock)
#define up_read(l) assert(!--*(l) && !u.lock && !h.mutex)
#define down_write(l) assert(u.lease.sealed && !u.lease.owner && !(*(l))++)
#define up_write(l) assert(!--*(l) && u.removed)
#define mutex_lock(l) assert(u.ioctl_sem && ((l) == &h.mutex || h.mutex) && !(*(l))++)
#define mutex_unlock(l) assert(!--*(l))
#define hrtimer_setup(t,fn,clk,mode) do { assert((clk)==7 && (mode)==3); (t)->fire = fn; } while (0)
#define hrtimer_start(t,d,mode) do { assert((mode)==3 && u.audio.timer_lock); (t)->at = d; } while (0)
#define hrtimer_cancel(t) do { assert(!u.audio.timer_lock && !u.lock); (t)->at = 0; } while (0)
#define INIT_WORK(w,fn) ((w)->run = fn)
static void schedule_work(struct work_struct *w)
{
    assert(u.audio.timer_lock && u.lease.queued && !w->pending);
    w->pending = true;
    ++queued;
}
static void flush_work(struct work_struct *w)
{
    assert(!u.audio.timer_lock && !u.lock && !u.ioctl_sem && !h.mutex);
    if (w->pending) {
        w->pending = false;
        w->run(w);
    }
}
''' + csrc.source('ua_mkii_lease.h') + r'''
static unsigned char bar[0x10000];
static struct pci_dev pci;
static bool present, dead_sample;
static int accesses, probes;
#define atomic_set(p,v) (*(p) = (v))
#define WRITE_ONCE(x,v) ((x) = (v))
#define unlikely(v) (v)
#define U32_MAX (~0u)
#define pci_device_is_present(p) (assert(!u.audio.timer_lock && (p) == &pci), ++probes, present)
#define ua_strips_live(u) true
#define ua_strips_mkii_monitor(u) 0
#define ua_mkii_link_failure(u) NULL
#define ua_mkii_send_idle(u,wr,rd) ((wr) == (rd))
#define ua_mkii_ax_matches(v,want) ((v) == (want))
#define UA_AX_CTRL_START 15
#define dev_dbg(...) ((void)0)
static u32 ioread32(unsigned char *p);
#define iowrite32(v,p) ((void)(v), (void)(p), ++accesses)
#define __maybe_unused
#define to_pci_dev(d) container_of(d, struct pci_dev, dev)
#define pci_get_drvdata(p) (assert((p) == &pci), &u)
#define ua_mkii_mute_retire(u) assert((u)->shutdown)
#define ua_pause_set(...) assert(0)
#define ua_quiesce_device(...) assert(0)
#define snd_pcm_substream_chip(s) (&u)
#define SNDRV_PCM_STREAM_PLAYBACK 0
#define UA_DIR_PLAY 1
#define UA_DIR_REC 0
#define SNDRV_PCM_POS_XRUN (~0UL)
#define smp_load_acquire(p) (*(p))
#define test_bit(bit,p) (!!(*(p) & (1UL << (bit))))
#define ua_period_irq_stale(a,d) false
#define ua_err_count(ua,e) assert((ua)->shutdown)
#define snd_pcm_stream_lock(s) ((void)0)
#define snd_pcm_stream_unlock(s) ((void)0)
#define snd_pcm_running(s) true
#define snd_pcm_stop(s,state) assert(u.shutdown)
#define snd_pcm_period_elapsed_under_stream_lock(s) assert(0)
''' + checks + r'''
static u32 ioread32(unsigned char *p)
{
    accesses++;
    if (p == bar + UA_REG_AX_SAMPLE_POS && dead_sample) {
        dead_sample = false;
        return U32_MAX;
    }
    return p == bar + UA_REG_AX_CONTROL ? UA_AX_CTRL_START : 7;
}
static int pending;
#define BIT(n) (1u << (n))
#define ua_mkii_direct_mask(ua) pending
#define ua_mkii_direct_stage(ua,ch,on) (assert(!(ua)->audio.timer_lock && !(ch) && !(on)), 0)
#define ua_mkii_send_complete(ua,mask,expires) (assert(!(mask) && !(expires)), pending = 0, result)
static int ua_mkii_direct_publish(struct ua_device *ua, bool ok)
{
    assert(ua->lock && h.mutex && ua->ioctl_sem && ua->audio.timer_lock);
    assert(ok && !ua->shutdown && !ua->removed && ua_mkii_lease_until_locked(ua) == budget);
    ++calls;
    assert(ua_mkii_lease_enabled_locked(ua) && !ua_mkii_lease_available_locked(ua));
    assert(ua_mkii_lease_live_locked(ua));
    ua_mkii_lease_retire_locked(ua);
    ua_mkii_lease_empty_locked(ua);
    assert(ua->lease.owner && ua->lease.queued && !ua->lease.work.pending);
    return 0;
}
''' + csrc.extract(send, 'static int ua_mkii_send_withdraw(') + r'''
static void setup(void)
{
    assert(!one.refs && !reused.refs && !u.lease.work.pending);
    pending = 1;
    present = true;
    probes = accesses = 0;
    u = (struct ua_device){.host=&h, .dsps_connected=true, .mkii_duplex=true, .regs=bar, .pdev=&pci,
        .audio={.transport_running=true, .connected=true, .dsp_service_running=true,
                .transport_gen=1}};
    now = 100;
    ua_mkii_lease_init(&u);
    u.audio.timer_lock = 1;
    assert(ua_mkii_lease_revision_locked(&u) == 1);
    assert(!ua_mkii_lease_arm_locked(&u, 200, true));
    assert(ua_mkii_lease_arm_locked(&u, 200, false));
    assert(one.refs == 1 && u.lease.timer.at == 200);
}
int main(void)
{
    setup();
    issuing_tgid = &reused;
    assert(!ua_mkii_lease_arm_locked(&u, 300, true));
    assert(!ua_mkii_lease_arm_locked(&u, 300, false));
    issuing_tgid = &one;
    assert(ua_mkii_lease_arm_locked(&u, 300, false) && u.lease.timer.at == 200);
    assert(ua_mkii_lease_arm_locked(&u, 300, true) && u.lease.timer.at == 300);
    u.audio.timer_lock = 0;
    now = 201;
    u.lease.timer.fire(&u.lease.timer); /* old callback delayed past renewal */
    assert(!queued && one.refs == 1);
    now = 300;
    u.audio.timer_lock = 1;
    assert(!ua_mkii_lease_arm_locked(&u, 400, true)); /* expiry beats callback */
    u.audio.timer_lock = 0;
    now = 500;
    u.lease.timer.fire(&u.lease.timer);
    budget = 300 + 2 * NSEC_PER_SEC;
    assert(queued == 1 && ua_mkii_lease_blocked(&u) && u.lease.revision == 2);
    flush_work(&u.lease.work);
    assert(!ua_mkii_lease_blocked(&u) && calls == 1 && u.lease.revision == 4);

    setup();
    ua_mkii_lease_empty_locked(&u); /* aborted first post or confirmed last OFF */
    u.audio.timer_lock = 0;
    now = 220;
    u.lease.timer.fire(&u.lease.timer);
    assert(queued == 1 && !one.refs);

    setup();
    ua_mkii_lease_retire_locked(&u); /* STOP during post */
    budget = now + 2 * NSEC_PER_SEC;
    now = 170;
    ua_mkii_lease_empty_locked(&u); /* simultaneous OFF cannot release it */
    assert(one.refs && !ua_mkii_lease_arm_locked(&u, 400, true));
    u.audio.timer_lock = 0;
    ua_mkii_lease_join(&u, false);
    ua_mkii_lease_join(&u, false);
    assert(queued == 2 && calls == 2 && !one.refs);
    ua_mkii_lease_detached(&u);
    assert(ua_mkii_lease_blocked(&u));
    ua_mkii_lease_detached(&u);
    assert(!ua_mkii_lease_blocked(&u) && u.audio.mkii_mute_stopped);

    setup();
    u.audio.timer_lock = 0;
    result = -EIO;
    ua_mkii_lease_join(&u, false);
    ua_mkii_lease_detached(&u);
    assert(ua_mkii_lease_blocked(&u) && errors == 1 && calls == 3);
    ua_mkii_lease_shutdown(&u);
    assert(!one.refs && calls == 3 && !u.lease.timer.at);

    setup();
    u.audio.timer_lock = 0;
    u.shutdown = true; /* surprise removal: release without sending */
    ua_mkii_lease_shutdown(&u);
    assert(u.removed && !one.refs && errors == 2 && calls == 3 && queued == 4);
    u.audio.timer_lock = 1;
    ua_mkii_lease_retire_locked(&u);
    assert(!ua_mkii_lease_arm_locked(&u, 400, false) && !u.lease.work.pending);

    for (int fault = 0; fault < 5; fault++) {
        struct snd_pcm_runtime rt = {8192, 128};
        struct snd_pcm_substream rec = {&rt, 1};
        setup();
        u.audio.timer_lock = 0;
        result = 0;
        if (fault < 2) {
            dead_sample = true;
            if (!fault)
                assert(ua_pcm_pointer(&rec) == SNDRV_PCM_POS_XRUN);
            else {
                u.audio.running_subs = 1;
                u.audio.mkii_first_poll[UA_DIR_REC] = true;
                ua_period_check(&u.audio, &rec, UA_DIR_REC, 7, false);
                assert(u.audio.pstats.stops == 1);
            }
            assert(!dead_sample && accesses == 1 && u.shutdown);
        } else {
            present = false;
            if (fault == 2)
                assert(ua_suspend(&pci.dev) == -EBUSY && u.shutdown);
            else if (fault == 3)
                assert(!ua_mkii_send_transport(&u) && u.shutdown); /* renewal */
            /* fault 4 first discovers absence in withdrawal work */
        }
        if (fault < 4 && one.refs) {
            present = true;
            u.audio.timer_lock = 1;
            assert(!ua_mkii_lease_arm_locked(&u, 400, true));
            u.audio.timer_lock = 0;
        }
        ua_mkii_lease_join(&u, false);
        assert(u.shutdown && u.lease.failed && !one.refs && calls == 3);
        present = true; /* all further hardware responses would be healthy */
        assert(ua_pcm_pointer(&rec) == SNDRV_PCM_POS_XRUN);
        assert(!ua_mkii_send_transport(&u));
        ua_write(&u, UA_REG_DMA_CTRL, 7);
        assert(accesses == (fault < 2) && probes == (fault >= 2));
        ua_mkii_lease_shutdown(&u);
        assert(!one.refs && queued == 5 + fault && errors == 3 + fault);
    }
}
''')


def test_lease_joins():
    core, audio = csrc.source('ua_core.c'), csrc.source('ua_audio.c')

    def ordered(src, fn, *steps):
        body = csrc.extract(src, fn)
        offsets = [body.index(step) for step in steps]
        assert offsets == sorted(offsets), fn

    ordered(audio, 'int ua_audio_init(', 'spin_lock_init(&audio->timer_lock)',
            'ua_mkii_lease_init(ua)', 'ua_mkii_mute_init(ua)')
    ordered(audio, 'static int ua_pcm_prepare(', 'ua_mkii_lease_blocked(ua)', 'ua_mkii_reset_playback')
    ordered(audio, 'static int ua_pcm_trigger(', 'ua_mkii_lease_blocked_locked(ua)', '__set_bit(',
            'case SNDRV_PCM_TRIGGER_SUSPEND:', 'ua_mkii_lease_retire_locked(ua)', '__clear_bit(')
    for name, change in [('close', 'audio->play_sub = NULL'), ('hw_free', 'audio->stream_rate[')]:
        ordered(audio, 'static int ua_pcm_' + name + '(', 'ua_mkii_lease_join(ua, false)',
                change, 'ua_mkii_lease_detached(ua)')
    ordered(core, 'static void ua_remove(', 'ua_mkii_lease_join(ua, true)', 'down_write(',
            'ua_dsp_service_stop(ua)')
    ordered(core, 'static void ua_probe_unwind_dsp(', 'if (audio)', 'ua_mkii_lease_shutdown(ua)',
            'ua_dsp_service_stop(ua)')
    ordered(core, 'static void ua_shutdown(', 'atomic_set(&ua->shutdown, 1)',
            'ua_mkii_lease_shutdown(ua)', 'ua_quiesce_device(')
    ordered(core, 'static void ua_quiesce_device(', 'pci_device_is_present(pdev)',
            'atomic_set(&ua->shutdown, 1)', 'cancel_work_sync(', 'ua_dsp_service_stop(ua)')
    ordered(core, 'static pci_ers_result_t ua_error_detected(', 'atomic_set(&ua->shutdown, 1)',
            'ua_mkii_lease_shutdown(ua)', 'ua_plugin_device_lost(')
