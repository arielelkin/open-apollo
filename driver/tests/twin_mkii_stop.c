// SPDX-License-Identifier: GPL-2.0-only
/* Kernel stand-ins only. test_twin_mkii_stop.py inserts production callbacks. */
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdbool.h>
#include <assert.h>
#define PCM_FIXTURE
#define U32_MAX UINT32_MAX
#define UA_SAMPLE_BYTES 4
#define DIV_ROUND_UP(n,d) (((n)+(d)-1)/(d))
#define smp_store_release(p, v) (*(p) = (v))
#define smp_load_acquire(p) (*(p))
#define NSEC_PER_SEC 1000000000ULL
typedef uint64_t u64;
#define UA_MAX_CHANNELS 64
#define UA_MAX_BUF_FRAMES 8192
#define SNDRV_PCM_POS_XRUN ((snd_pcm_uframes_t)-1)
#define test_bit(n,p) (*(p) & (1UL << (n)))
#define ua_period_irq_stale(a,d) false
static unsigned int xrun_stops;
#define ua_err_count(u,e) (++xrun_stops)
#define UA_CHAN_NO_SLOT 255
#define min(x,y) ((x) < (y) ? (x) : (y))
#define frames_to_bytes(rt,n) ((rt)->channels * 4 * (n))
#define container_of(p,t,m) ((t *)((char *)(p) - offsetof(t,m)))
#define dev_dbg(d,...) do { if (0) fprintf(stderr, __VA_ARGS__); } while (0)
#define mutex_lock(p) _Generic((p), atomic_int *: writer_lock, default: checked_lock)(p)
#define mutex_unlock(p) assert(--*(p) == 0)
#define mutex_trylock(p) (!atomic_exchange(p, 1))
#include <pthread.h>
#include <stdatomic.h>
#include <sched.h>
static pthread_rwlock_t ring_lock = PTHREAD_RWLOCK_INITIALIZER;
static pthread_rwlock_t play_lock = PTHREAD_RWLOCK_INITIALIZER;
#define sem_lock(p) ((p) == &a->dma_sem ? &ring_lock : &play_lock)
static atomic_bool fault_wait, copying, waiting_for_writer, waiting_for_play;
static int fault_after;
static void checked_lock(int *p) { assert(++*p == 1); }
static void writer_lock(atomic_int *p)
{
	while (atomic_exchange(p, 1)) {
		atomic_store(&waiting_for_writer, true);
		sched_yield();
	}
}
static void lock_exclusive(pthread_rwlock_t *lock)
{
	if (!pthread_rwlock_trywrlock(lock))
		return;
	if (lock == &play_lock)
		atomic_store(&waiting_for_play, true);
	assert(!pthread_rwlock_wrlock(lock));
}
#define down_read(p) do { assert(!pthread_rwlock_rdlock(sem_lock(p))); ++*(p); } while (0)
#define down_write(p) do { lock_exclusive(sem_lock(p)); ++*(p); } while (0)
#define up_read(p) do { --*(p); assert(!pthread_rwlock_unlock(sem_lock(p))); } while (0)
#define up_write up_read
#define down_read_trylock(p) (!pthread_rwlock_tryrdlock(sem_lock(p)) && ++*(p))
#define down_write_trylock(p) (!pthread_rwlock_trywrlock(sem_lock(p)) && ++*(p))
#define bitmap_set(map, start, n) memset((map) + (start), 1, (n))
#define bitmap_clear(map, start, n) memset((map) + (start), 0, (n))
static unsigned long find_first_bit(char *p, unsigned long size)
{
	unsigned long i = 0;

	while (i < size && !p[i])
		i++;
	return i;
}
static unsigned long find_next_zero_bit(char *p, unsigned long size, unsigned long i)
{
	while (i < size && p[i])
		i++;
	return i;
}
static bool fail_alloc;
#define vzalloc(n) (assert(!a->dma_sem && ua->lock), fail_alloc ? NULL : calloc(1,n))
#define vfree(p) free(p)
struct hw { unsigned rates, rate_min, rate_max, channels_min, channels_max; };
struct device { int id; };
struct pci_dev { struct device dev; };
struct ua_chan_map { unsigned int channels; unsigned char slot[64]; };
struct ua_io_layout {
	struct ua_chan_map map[2];
	unsigned int play_hw, rec_hw, rate, mode[2];
	bool active;
};
struct ua_dma_ring { char *cpu, *device; size_t bytes; };
struct iov_iter { char *p; size_t left; };
/* split */
	char *mkii_shadow;
	bool mkii_staging;
	pthread_mutex_t mkii_silence_lock;
	char mkii_silence[UA_MAX_BUF_FRAMES];
	atomic_int dma_sem, mkii_play_sem, mkii_writer;
	int io_lock;
	unsigned int io_map_rate, io_map_mode[2];
	bool io_layout_stale;
	unsigned int stream_rate[2];
	unsigned int play_channels, rec_channels, buf_frame_size;
	unsigned int frame_cfg_last;
	struct {
		unsigned elapsed[2][2], stops;
		int phase_sum, phase_n, phase_max, phase_win_sum, phase_win_n;
	} pstats;
	pthread_mutex_t lock;
	struct snd_pcm_substream *play_sub, *rec_sub;
	unsigned long churn_last_jiffies, churn_block_until;
	u32 churn_count, churn_last_sample_pos, sample_rate, rate_index, play_pos, rec_pos;
	u32 ax_fault_latch, ax_fault_count[2], ax_fault_status, ax_fault_last_ctrl;
	u32 timer_frames, timer_cfg, timer_start_info;
	u32 frame_ctr_first[3], frame_ctr_final[3], frame_ctr_ms[3], frame_ctr_seen[3];
	bool timer_last_valid, irq_dead;
	char *play_buf, *rec_buf;
	struct ua_dma_ring play_ring, rec_ring;
	struct ua_chan_map chan_map[2];
	bool io_map_active, rec_debug_done;
	bool dma_test_active, connected, dsp_service_running, transport_running;
/* split */
static struct ua_device ua;
static struct ua_audio *a = &ua.audio;
static void quiet(void);
#define ua_event_post(...) ((void)0)
#define ua_io_map_log(...) ((void)0)
#define dev_info(...) ((void)0)
#define ua_io_map_compute(u,l) ((void)0) /* caller supplies the computed map */
#define ua_io_map_force_reprepare(u) assert(0)
#define lockdep_assert_held(p) assert(*(p))
static void ua_audio_set_hw_layout(struct ua_audio *audio, unsigned int p, unsigned int r)
{
	assert(audio->dma_sem && p == audio->play_channels && r == audio->rec_channels);
}
static u32 regs[0xc400 / 4] = {
	[UA_REG_FPGA_REV / 4] = 1,
	[UA_REG_AX_SAMPLE_POS / 4] = 1064,
	[UA_REG_AX_FRAME_CTR / 4] = 8,
	[UA_REG_DMA_CTRL / 4] = 7,
};
#define revision regs[UA_REG_FPGA_REV / 4]
#define cursor regs[UA_REG_AX_SAMPLE_POS / 4]
static bool manual_clock, frozen;
static u64 ticks;
#define ktime_get_ns() ticks
static u32 ua_read(struct ua_device *u, u32 reg)
{
	assert(!u->shutdown && reg / 4 < ARRAY_SIZE(regs));
	return regs[reg / 4];
}
static void (*at_tail)(void);
static void usleep_range(unsigned lo, unsigned hi)
{
	assert(lo <= hi && lo);
	ticks += lo * 1000;
	if (!frozen)
		cursor = (cursor + lo * 48 / 1000) % UA_MAX_BUF_FRAMES;
	if (at_tail)
		at_tail();
}
static pthread_t running_work;
static bool join_worker;
static atomic_bool in_sync, cancelling;
static void cancel_work_sync(struct work_struct *work)
{
	assert(ua.lock && work == &a->mkii_play_work);
	if (join_worker) {
		atomic_store(&cancelling, true);
		assert(!pthread_join(running_work, NULL));
		join_worker = false;
	}
	work->pending = false;
}
static void iov_iter_advance(struct iov_iter *it, size_t n)
{
	assert(it->left >= n);
	it->left -= n;
	it->p += n;
}
static size_t transfer(void *buf, size_t n, struct iov_iter *it, bool write)
{
	if (atomic_load(&fault_wait) && !fault_after--) {
		atomic_store(&copying, true);
		while (atomic_load(&fault_wait))
			sched_yield();
	}
	n = min(n, it->left);
	if (write) memcpy(buf, it->p, n);
	else if (buf) memcpy(it->p, buf, n);
	else memset(it->p, 0, n);
	iov_iter_advance(it, n);
	return n;
}
#define copy_from_iter(b,n,it) transfer(b,n,it,true)
#define copy_to_iter(b,n,it) transfer(b,n,it,false)
#define iov_iter_zero(n,it) transfer(NULL,n,it,false)
static void (*on_sync)(void), (*on_acquire)(void);
static atomic_bool playback_sync;
static void ua_dma_ring_sync(struct device *d, struct ua_dma_ring *r,
			     size_t off, size_t len, bool out)
{
	assert(a->dma_sem && d == &ua.pdev->dev && off + len <= r->bytes);
	if (r == &a->play_ring) {
		assert(!atomic_exchange(&playback_sync, true));
		if (!out && on_acquire)
			on_acquire();
		if (out && on_sync)
			on_sync();
	}
	memcpy((out ? r->device : r->cpu) + off,
	       (out ? r->cpu : r->device) + off, len);
	if (r == &a->play_ring)
		atomic_store(&playback_sync, false);
}
#define dev_info_ratelimited(...) ((void)0)
#define dev_err(...) ((void)0)
#define ua_pause_clear(u,r) ((void)0)
#define ua_dsp_service_start(u) ((void)0)
static bool panel_blocked;
static bool ua_mkii_admission_ready(struct ua_device *u, bool parked)
{
	assert(u->lock && !parked);
	return !panel_blocked;
}
#ifdef PREPARED_LIFETIME
/* The map, panel and clock are already admitted at native 48 kHz. */
#define SNDRV_PCM_RATE_48000 128
#define SNDRV_PCM_FORMAT_S32_LE 10
#define SNDRV_PCM_IOCTL1_RESET 1
#define snd_pcm_hw_constraint_minmax(...) ((void)0)
#define snd_pcm_hw_constraint_msbits(...) 0
#define snd_pcm_hw_rule_add(...) ((void)0)
#define snd_pcm_lib_ioctl(...) (assert(false), -EINVAL)
#define snd_pcm_stream_lock_irqsave(s,f) ((f) = 0)
#define snd_pcm_stream_unlock_irqrestore(s,f) ((void)(f))
#define snd_pcm_running(s) (a->running_subs & BIT((s)->stream ? UA_DIR_REC : UA_DIR_PLAY))
static struct hw ua_pcm_hw;
struct snd_pcm_hw_params { unsigned rate, channels, format, frames; };
#define params_rate(hw) ((hw)->rate)
#define params_channels(hw) ((hw)->channels)
#define params_format(hw) ((hw)->format)
#define params_buffer_size(hw) ((hw)->frames)
#define HZ 1000
#define time_before(x,y) ((long)((x) - (y)) < 0)
#define mkii_direct false
#define ua_mkii_lease_available_locked(u) false
#define NSEC_PER_MSEC 1000000ULL
#define ktime_get_boottime_ns() (ticks + 1)
#define dev_warn_ratelimited(...) ((void)0)
#define udelay(...) ((void)0)
#define msleep(...) assert(false)
#define period_irq false
#define roundup(x,y) (DIV_ROUND_UP(x,y) * (y))
#define ua_disable_vector(u,v) assert((v) == UA_IRQ_VEC_END_BUFFER)
#define ua_audio_stall_qos(u,on) ((void)0)
#define ua_io_map_open_channels(u,d,f) (*(f) = a->buf_frame_size, a->chan_map[d].channels)
#define ua_io_map_prepare(u) assert((u)->lock && a->io_map_active)
#define ua_io_map_needs_restart(u) a->io_layout_stale
#define ua_io_map_check_stream(u,s) assert((u)->lock)
#define rate_change 0
#define ua_audio_hi_from_hi(u,r) assert((r) == 48000)
#define ua_pause_set(...) assert(false)
#define ua_audio_rate_change_kext(...) (assert(false), -EINVAL)
#define ua_rate_to_index(...) (assert(false), -EINVAL)
#define ua_audio_hi_dwell(...) assert(false)
#define ua_audio_disconnect_hw(...) assert(false)
#define ua_audio_connect(...) (assert(false), -EINVAL)
#define ua_dsp_irq_arm(...) assert(false)
#define ua_io_map_settle(...) false
#define ua_io_map_restart_transport(...) (assert(false), -EINVAL)
#define ua_period_irq_settle(...) (assert(false), -EINVAL)
#define report_delay false
#define ua_known_delay(...) 0
/* ax */
static unsigned writes, starts, transport_stops, clocks;
#define ua_audio_post_start_clock(u) assert(a->transport_running && ++clocks == starts)
static void ua_write(struct ua_device *u, u32 reg, u32 value)
{
	assert(u->lock && !u->shutdown);
	if (a->transport_running) {
		assert(reg == UA_REG_AX_CONTROL && !value && !writes);
		transport_stops++;
	} else {
		assert(reg == pcm[writes].reg && value == pcm[writes].value);
		if (++writes == ARRAY_SIZE(pcm)) {
			writes = 0;
			starts++;
		}
	}
	regs[reg / 4] = value;
}
/* transport */
#else
#define snd_pcm_running(s) true
static int prepare_result;
static int ua_pcm_prepare_locked(struct ua_device *u, struct snd_pcm_substream *s)
{
	assert(u->lock && !a->dma_sem);
	return prepare_result;
}
#endif
#define snd_pcm_stream_lock(s) ((void)0)
#define snd_pcm_stream_unlock(s) ((void)0)
#define snd_pcm_period_elapsed_under_stream_lock(s) ((void)0)
#define snd_pcm_stop(s,state) ((void)0)
/* callbacks */
enum { N = 8192, P = 46, R = 34, OUT = 10, IN = 16 };
static u32 cpu[N + 1][P], bus[N][P], input[N][R], adc[N][R];
static u32 src[N][OUT], dst[N][IN];
static struct snd_pcm_status pos = {1056}, capture_pos = {1064};
static struct snd_pcm_runtime pr = { OUT, N, &pos, .period_size = 512, .rate = 48000, .min_align = 1 };
static struct snd_pcm_runtime cr = { IN, N, &capture_pos, .period_size = 512, .rate = 48000, .min_align = 1 };
static struct snd_pcm_substream play = { &ua, 0, &pr }, rec = { &ua, 1, &cr };
static void drain(void)
{
	if (!a->mkii_play_work.pending) return;
	a->mkii_play_work.pending = false;
	/* Most tests exercise identity mapping. A physical START at frame
	 * 1000 + 56 coincides with the logical playback position 1056.
	 */
	if (!manual_clock && !a->mkii_play_stopped)
		cursor = 1000;
	ua_mkii_play_work(&a->mkii_play_work);
	if (!manual_clock)
		cursor = 1064;
}
static int copy(struct snd_pcm_substream *s, int start, int count, int missing)
{
	int stride = s->runtime->channels * 4;
	struct iov_iter it = { s == &play ? (char *)src : (char *)dst,
			       count * stride - missing };
	return ua_pcm_copy(s, -1, start * stride, &it, count * stride);
}
static int copy_result;
static void *blocked_copy(void *stream)
{
	copy_result = copy(stream, 1, 2, 0);
	return NULL;
}
static pthread_t stall_copy(struct snd_pcm_substream *stream)
{
	pthread_t writer;

	fault_after = 1;
	atomic_store(&fault_wait, true);
	atomic_store(&copying, false);
	assert(!pthread_create(&writer, NULL, blocked_copy, stream));
	while (!atomic_load(&copying))
		sched_yield();
	return writer;
}
static void finish_copy(pthread_t writer, int expected)
{
	atomic_store(&fault_wait, false);
	assert(!pthread_join(writer, NULL));
	assert(copy_result == expected);
}
static void *worker(void *unused)
{
	drain();
	return NULL;
}
static void wait_for_cancel(void)
{
	on_sync = NULL;
	atomic_store(&in_sync, true);
	while (!atomic_load(&cancelling))
		sched_yield();
}
/* Hold the STOP worker inside the DMA sync. Cancellation has to wait for
 * that worker without holding dma_sem, before the next write is allowed.
 */
static void running_clear(bool release)
{
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	atomic_store(&in_sync, false);
	atomic_store(&cancelling, false);
	on_sync = wait_for_cancel;
	join_worker = true;
	assert(!pthread_create(&running_work, NULL, worker, NULL));
	while (!atomic_load(&in_sync))
		sched_yield();
	if (release) {
		assert(!ua_pcm_hw_free(&play) && !join_worker);
		assert(copy(&play, 0, 1, 0) == -EPIPE);
	}
	assert(!ua_pcm_prepare(&play) && !join_worker && !bus[0][0]);
	assert(!copy(&play, 0, 1, 0) && !bus[0][0]);
	drain();
	assert(!bus[0][0] && !a->dma_sem && !ua.lock);
}
/* Neither a page fault in capture nor one in a live playback copy
 * should keep the last playback buffer repeating after STOP.
 */
static void racing_stop(struct snd_pcm_substream *stream)
{
	pthread_t writer = stall_copy(stream), work;

	if (stream == &play)
		assert(copy(&play, 1, 2, 0) == -EBUSY);
	assert(!cpu[1][0] && !bus[1][0]); /* first frame is private */
	assert(bus[0][0]);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	assert(!pthread_create(&work, NULL, worker, NULL));
	assert(!pthread_join(work, NULL));
	quiet();
	finish_copy(writer, stream == &play ? -EPIPE : 0);
	assert(!a->dma_sem && !a->mkii_play_sem && !a->mkii_writer);
	quiet();
}
/* A blocked prefill owns its partial frames until the copy completes.
 * START must not hand the first frame to DMA while the second can fail.
 */
static void racing_start(void)
{
	pthread_t writer, work;

	assert(!ua_pcm_prepare(&play));
	writer = stall_copy(&play);
	assert(copy(&play, 1, 2, 0) == -EBUSY);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	atomic_store(&waiting_for_play, false);
	assert(!pthread_create(&work, NULL, worker, NULL));
	while (!atomic_load(&waiting_for_play))
		sched_yield();
	quiet();
	finish_copy(writer, 0);
	assert(!pthread_join(work, NULL));
	assert(bus[1][0] == src[0][0] && bus[2][0] == src[1][0]);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	drain();
	quiet();
}

static void faults(void)
{
	for (int mapped = 1; mapped >= 0; --mapped) {
		a->io_map_active = mapped;
		for (int cut = 1; cut <= 120; ++cut) {
			memset(cpu, 77, sizeof(bus));
			memset(bus, 77, sizeof(bus));
			memset(src, 55, 3 * sizeof(*src));
			assert(copy(&play, N-1, 3, cut) == -EFAULT);
			for (int f = -2; f <= 3; ++f)
				for (int c = 0; c < P; ++c) {
					u32 expected = f < 2 && f >= -1 ? 0 : 0x4d4d4d4d;
					assert(cpu[(f+N)%N][c] == expected && bus[(f+N)%N][c] == expected);
				}
		}
	}
	a->io_map_active = true;
	a->chan_map[1].slot[0] = P;
	assert(copy(&play, 2, 1, 0) == -EINVAL && !bus[2][0]);
	a->chan_map[1].slot[0] = 0;
	assert(copy(&rec, N-1, 3, 1) == -EFAULT);
}

static void quiet(void)
{
	for (int f = 0; f < N; ++f)
		for (int c = 0; c < P; ++c)
			assert(!bus[f][c] && !cpu[f][c]);
	assert(cpu[N][0] == 42); /* just past the ring */
}

static void *release_playback(void *unused)
{
	assert(!ua_pcm_hw_free(&play));
	return NULL;
}

static void cancel_writer(void)
{
	pthread_t writer, reset;

	/* Release with START queued must retire both rings. */
	assert(!ua_pcm_prepare(&play));
	assert(!copy(&play, 0, 1, 0));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	assert(a->mkii_play_work.pending);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	assert(!ua_pcm_hw_free(&play));
	assert(!a->mkii_staging && !a->mkii_play_work.pending);
	quiet();

	/* Drop a stalled live write. Clear DMA first, then retire the
	 * private ring once the writer has observed STOP.
	 */
	assert(!ua_pcm_prepare(&play));
	assert(!copy(&play, 0, 1, 0));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	drain();
	assert(bus[0][0]);
	writer = stall_copy(&play);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	atomic_store(&waiting_for_writer, false);
	assert(!pthread_create(&reset, NULL, release_playback, NULL));
	while (!atomic_load(&waiting_for_writer))
		sched_yield();
	quiet();
	assert(a->mkii_play_stopped);
	finish_copy(writer, -EPIPE);
	assert(!pthread_join(reset, NULL));
	for (size_t i = 0; i < UA_MAX_BUF_FRAMES * UA_MAX_CHANNELS * UA_SAMPLE_BYTES; ++i)
		assert(!a->mkii_shadow[i]);
	assert(ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START) == -EPIPE);
	drain();
	quiet();
}

static void change_map(void)
{
	struct ua_io_layout layout = { .play_hw = P, .rec_hw = R,
				       .rate = 48000, .active = true };

	assert(!ua_pcm_prepare(&play));
	assert(!copy(&play, 0, 1, 0));
	memcpy(layout.map, a->chan_map, sizeof(layout.map));
	mutex_lock(&ua.lock);
	mutex_lock(&a->io_lock);
	/* Re-reading the same slots must preserve the prefill. */
	ua_io_map_update_into(&ua, "unchanged", &layout);
	assert(!a->mkii_play_stopped && a->mkii_staging);
	/* Move the stereo pair without changing the hardware stride. */
	layout.map[UA_DIR_PLAY].slot[0] = P-2;
	layout.map[UA_DIR_PLAY].slot[1] = P-1;
	ua_io_map_update_into(&ua, "changed", &layout);
	mutex_unlock(&a->io_lock);
	mutex_unlock(&ua.lock);
	assert(ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START) == -EPIPE);
	assert(copy(&play, 1, 1, 0) == -EPIPE);
	assert(!ua_pcm_prepare(&play) && !copy(&play, 1, 1, 0));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	drain();
	assert(!bus[0][0] && !bus[1][0] && !bus[1][1]);
	assert(bus[1][P-2] == src[0][0] && bus[1][P-1] == src[0][1]);
	assert(!copy(&play, N-1, 2, 0));
	assert(bus[N-1][P-2] == src[0][0] && bus[N-1][P-1] == src[0][1]);
	assert(bus[0][P-2] == src[1][0] && bus[0][P-1] == src[1][1]);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	drain();
	quiet();
	a->chan_map[UA_DIR_PLAY].slot[0] = 0;
	a->chan_map[UA_DIR_PLAY].slot[1] = 1;
}

static void more_silence(void)
{
	/* A request arriving while the owner drains must also be serviced. */
	on_sync = NULL;
	assert(!ua_pcm_silence(&play, -1, 5 * OUT * 4, OUT * 4));
	assert(!ua_pcm_silence(&play, -1, 2 * OUT * 4, OUT * 4));
}

static void silence_in_sync(void)
{
	/* A pointer update requests silence during a live publish. Both
	 * adjacent and overlapping frames can share its DMA sync page.
	 */
	on_sync = NULL;
	assert(a->mkii_play_sem && !a->mkii_play_stopped);
	assert(!ua_pcm_silence(&play, -1, (N - 1) * OUT * 4, 2 * OUT * 4));
	assert(!ua_pcm_silence(&play, -1, 2 * OUT * 4, OUT * 4));
	assert(!ua_pcm_silence(&play, -1, 2 * OUT * 4, 2 * OUT * 4));
	assert(!a->mkii_play_stopped && !a->mkii_play_work.pending);
	/* The current sync still owns these samples. */
	assert(cpu[0][0] && cpu[2][0] && cpu[3][0] && cpu[N-1][0]);
	on_sync = more_silence;
}

static void check_silence(int written_start, int written_count)
{
	assert(!on_sync && !a->mkii_play_stopped && !a->mkii_play_work.pending);
	assert(ua_pcm_pointer(&play) == 1064);
	for (int f = 0; f < N; f++) {
		int offset = (f + N - written_start) % N;
		bool written = offset < written_count;
		bool silence = f == 0 || f == 2 || f == 3 || f == 5 || f == N-1;
		const u32 *samples = src[written ? offset : f];

		for (int c = 0; c < P; c++) {
			u32 expected = (silence && !written) || c >= OUT ? 0 : samples[c];
			assert(cpu[f][c] == expected && bus[f][c] == expected);
		}
	}
}

static void live_silence(void)
{
	unsigned int xruns = xrun_stops;

	assert(!ua_pcm_prepare(&play));
	assert(!copy(&play, 0, N, 0));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	on_sync = silence_in_sync;
	drain();
	check_silence(0, 0);

	/* ALSA advances appl_ptr after copy. Keep the newly written frames
	 * even if silence based on the old appl_ptr overlaps them.
	 */
	assert(!copy(&play, 0, N, 0));
	on_sync = silence_in_sync;
	assert(!copy(&play, 1, 2, 0));
	check_silence(1, 2);
	assert(!copy(&play, 0, N, 0));
	on_sync = silence_in_sync;
	assert(!copy(&play, N-1, 2, 0));
	check_silence(N-1, 2);
	assert(xrun_stops == xruns);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	drain();
	quiet();
}

static void stop_in_sync(void)
{
	on_sync = NULL;
	assert(a->dma_sem && !ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
}

static void prefill(void)
{
	assert(!ua_pcm_prepare(&play));
	assert(!copy(&play, 1, 1, 0));
	revision = UINT32_MAX;
	assert(ua_pcm_prepare(&play) == -ENODEV);
	assert(ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START) == -EPIPE);
	revision = 1;
	assert(ua.mkii_pcm_failed && ua_pcm_prepare(&play) == -EIO);
	assert(ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_START) == -EPIPE);
	ua.mkii_pcm_failed = false; /* New probe. */
	assert(!ua_pcm_prepare(&play));
	assert(!copy(&play, 2, 2, 0));
	assert(!ua_pcm_silence(&play, -1, 3 * OUT * 4, OUT * 4));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	assert(!copy(&play, 4, 1, 0));
	assert(copy(&play, N-1, 2, 1) == -EFAULT);
	quiet();
	drain();
	assert(!bus[N-1][0] && !bus[0][0] && !bus[1][0]);
	assert(bus[2][0] == src[0][0] && !bus[3][0] && bus[4][0] == src[0][0]);
	assert(!ua_pcm_silence(&play, -1, 2 * OUT * 4, OUT * 4) && !bus[2][0]);
	assert(!copy(&play, N-1, 2, 0));
	assert(bus[N-1][0] && bus[0][0] && !bus[N-1][P-1]);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	drain();
	quiet();

	/* STOP arrives during the START sync. Clear before the worker exits. */
	assert(!ua_pcm_prepare(&play));
	assert(!copy(&play, 0, 1, 0));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	on_sync = stop_in_sync;
	drain();
	assert(!on_sync && a->mkii_play_stopped);
	quiet();
	drain();

	/* Silence cannot sleep behind a publisher under the stream lock. */
	assert(!ua_pcm_prepare(&play));
	assert(!copy(&play, 0, 1, 0));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	down_write(&a->mkii_play_sem);
	assert(!ua_pcm_silence(&play, -1, 0, OUT * 4));
	up_write(&a->mkii_play_sem);
	drain();
	quiet();
	assert(ua_pcm_pointer(&play) == SNDRV_PCM_POS_XRUN && xrun_stops == 1);
	assert(ua_pcm_pointer(&rec) == 1064);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	assert(a->running_subs == 1 && a->period_timer_running);
}

/* Let capture run for more than a ring between prepare and playback.
 * Tag every frame so a misplaced first or last sample is observable.
 */
static unsigned origin, head;
static void check_tail_gap(void)
{
	at_tail = NULL;
	assert(ua_pcm_pointer(&play) == origin);
	for (int i = 1; i <= 64; i++)
		assert(!bus[(head + N - i) % N][0]);
	for (int i = 0; i < 8; i++)
		assert(bus[(head + i) % N][0] == src[i][0]);
}

static void miss_window(void)
{
	on_sync = NULL;
	cursor = (cursor + 48) % N;
}
static void stop_in_acquire(void)
{
	on_acquire = NULL;
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
}

static void moving_ring(void)
{
	const unsigned starts[][2] = { {17,545}, {N-1, N-33}, {4000, N-60} };
	const unsigned fills[] = { 12, 1024, N-63, N };

	manual_clock = true;
	memset(adc, 0xab, sizeof(adc));
	assert(!ua_pcm_prepare(&rec));
	capture_pos.hw_ptr = 2345;
	cursor = U32_MAX;
	assert(ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_START) == -ENODEV);
	cursor = N-2;
	assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_START));
	assert(ua_pcm_pointer(&rec) == 2345);
	for (int j = 0; j < 4; j++)
		adc[(N-2+j) % N][0] = 100 + j;
	cursor = 2;
	assert(ua_pcm_pointer(&rec) == 2349);
	assert(!copy(&rec, 2345, 4, 0));
	for (int j = 0; j < 4; j++)
		assert(dst[j][0] == 100U + j);
	ua_period_check(a, &rec, UA_DIR_REC, 5000, false);
	assert(a->last_rec_period_pos == 2349); /* sample predating START */

	for (unsigned i = 0; i < N; i++)
		for (int c = 0; c < OUT; c++)
			src[i][c] = 100000 * (1+c) + i;
	for (unsigned s = 0; s < sizeof(starts)/sizeof(starts[0]); s++) {
		for (unsigned f = 0; f < sizeof(fills)/sizeof(fills[0]); f++) {
			unsigned n = fills[f], base = starts[s][1];
			unsigned offset, periods = a->pstats.elapsed[0][UA_DIR_PLAY];

			pos.hw_ptr = origin = starts[s][0];
			head = (base + 56) % N;
			assert(!ua_pcm_prepare(&play));
			assert(!copy(&play, origin, n, 0));
			quiet();
			cursor = (base + N - 48) % N;
			assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
			assert(ua_pcm_pointer(&play) == origin);
			ua_period_check(a, &play, UA_DIR_PLAY, cursor, false);
			assert(a->pstats.elapsed[0][UA_DIR_PLAY] == periods);
			cursor = base;
			at_tail = check_tail_gap;
			drain();
			assert(!at_tail && !a->mkii_play_stopped);
			assert(ua_pcm_pointer(&play) == (origin + 8) % N);
			ua_period_check(a, &play, UA_DIR_PLAY, base, false);
			assert(a->last_play_period_pos == (origin + 8) % N);
			for (unsigned j = 0; j < N; j++) {
				for (int c = 0; c < P; c++) {
					u32 expected = j < n && c < OUT ? src[j][c] : 0;
					assert(bus[(head+j) % N][c] == expected);
				}
			}
			offset = (head + N - origin) % N;
			for (int j = 0; j < 2 * N; j += 23) {
				cursor = (head + j) % N;
				assert(ua_pcm_pointer(&play) == (origin + j) % N);
			}
			/* Independent logical and physical wrap on writes and silence. */
			for (int j = 0; j < 2; j++) {
				unsigned start = j ? N-1 : (2*N - offset - 1) % N;
				unsigned phys = (start + offset) % N;

				assert(!copy(&play, start, 3, 0));
				for (int k = 0; k < 3; k++)
					assert(bus[(phys+k) % N][0] == src[k][0]);
				assert(!ua_pcm_silence(&play, -1, start*OUT*4, 3*OUT*4));
				for (int k = 0; k < 3; k++)
					assert(!bus[(phys+k) % N][0]);
				assert(copy(&play, start, 3, 1) == -EFAULT);
				for (int k = 0; k < 3; k++)
					assert(!bus[(phys+k) % N][0]);
			}
			assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
			drain();
			quiet();
			assert(a->running_subs == 1);
		}
	}
	for (int fault = 0; fault <= 6; fault++) {
		cursor = 545;
		assert(!ua_pcm_prepare(&play));
		assert(!copy(&play, 17, N, 0));
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
		if (fault == 0) cursor = U32_MAX;
		if (fault == 1) frozen = true;
		if (fault == 2) on_sync = miss_window;
		if (fault == 3) on_acquire = stop_in_acquire;
		if (fault == 4) at_tail = stop_in_sync;
		drain();
		frozen = false;
		if (fault < 3) {
			unsigned before = a->pstats.stops;

			assert(ua_pcm_pointer(&play) == SNDRV_PCM_POS_XRUN);
			ua_period_check(a, &play, UA_DIR_PLAY, cursor, false);
			assert(a->pstats.stops == before + 1);
			assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
		} else if (fault >= 5) {
			unsigned dst_frame = (1100 + a->mkii_shift[UA_DIR_PLAY]) % N;

			if (fault == 5) on_acquire = stop_in_acquire;
			else on_sync = stop_in_sync;
			assert(copy(&play, 1100, 1, 0) == -EPIPE);
			assert(!bus[dst_frame][0]); /* before the queued STOP worker */
		}
		at_tail = NULL;
		drain();
		assert(a->running_subs == 1);
		quiet();
	}
	assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_STOP));
	assert(!ua_pcm_hw_free(&rec));
	assert(!ua_pcm_hw_free(&play));
	manual_clock = false;
	cursor = 1064;
	pos.hw_ptr = 1056;
	capture_pos.hw_ptr = 1064;
}

static void setup(void)
{
	static struct pci_dev pci;
	ua.pdev = &pci;
	ua.device_type = UA_DEV_APOLLO_TWIN_MKII;
	ua.num_dsps = 2;
	ua.mkii_duplex = true;
	atomic_store(&permit, 1);
	pthread_mutex_init(&a->timer_lock, NULL);
	pthread_mutex_init(&a->mkii_silence_lock, NULL);
	a->buf_frame_size = N;
	a->frame_cfg_last = 8;
	a->play_channels = P;
	a->rec_channels = R;
	a->play_buf = (char *)cpu;
	a->rec_buf = (char *)input;
	a->play_ring = (struct ua_dma_ring){ (char *)cpu, (char *)bus, sizeof(bus) };
	a->rec_ring = (struct ua_dma_ring){ (char *)input, (char *)adc, sizeof(input) };
	a->io_map_active = a->rec_debug_done = true;
	a->chan_map[0] = (struct ua_chan_map){ IN, { 0, 1, 26, 27 } };
	for (int c = 0; c < OUT; c++)
		a->chan_map[1].slot[c] = c;
	a->chan_map[1].channels = OUT;
	cpu[N][0] = 42;
}

#ifdef PREPARED_LIFETIME
static void prepare(struct snd_pcm_substream *s, unsigned int gen)
{
	assert(!ua_pcm_prepare(s));
	assert(ua.mkii_prepared && a->transport_running && a->transport_gen == gen);
	assert(starts == gen && clocks == gen && transport_stops == gen - 1 && !writes);
	assert(!a->running_subs && !a->period_timer_running);
	cursor += 48;
	assert(!ua_pcm_ioctl(s, SNDRV_PCM_IOCTL1_RESET, NULL));
	assert(s->runtime->status->hw_ptr == cursor);
}

static void configure(struct snd_pcm_substream *s, unsigned int gen)
{
	struct snd_pcm_hw_params hw = {48000, s->runtime->channels, SNDRV_PCM_FORMAT_S32_LE, N};

	assert(!ua_pcm_open(s));
	assert(!ua_pcm_hw_params(s, &hw));
	assert(a->transport_gen == (s == &play ? gen - 1 : gen));
	prepare(s, gen); /* implicit prepare on parameter commit */
}

static bool duplex(void)
{
	unsigned long flags, timer;
	bool live;

	down_read(&a->dma_sem);
	spin_lock_irqsave(&a->lock, flags);
	spin_lock_irqsave(&a->timer_lock, timer);
	live = ua_mkii_duplex_locked(&ua, ktime_get_boottime_ns() + NSEC_PER_SEC);
	spin_unlock_irqrestore(&a->timer_lock, timer);
	spin_unlock_irqrestore(&a->lock, flags);
	up_read(&a->dma_sem);
	return live;
}

static void prepared_lifetime(bool prior_close, bool kernel_stop)
{
	unsigned int gen = prior_close ? 2 : 1, first;

	setup();
	pthread_mutex_init(&a->lock, NULL);
	starts = transport_stops = clocks = writes = 0;
	manual_clock = true;
	ua.fw_v2 = ua.aceface_done = a->connected = a->dsp_service_running = true;
	ua.fpga_rev = revision;
	a->sample_rate = 48000;
	a->rate_index = UA_RATE_48000;

	/* The adapter trace begins with three opens per direction, then
	 * two more, all closed before committing parameters.
	 */
	for (int count = 3; count >= 2; count--) {
		for (int i = 0; i < count; i++)
			assert(!ua_pcm_open(&rec) && !ua_pcm_close(&rec));
		for (int i = 0; i < count; i++)
			assert(!ua_pcm_open(&play) && !ua_pcm_close(&play));
	}
	assert(!ua.mkii_pcm_open && !ua.mkii_prepared && !a->transport_gen && !starts);
	if (prior_close) {
		configure(&play, 1);
		assert(!ua_pcm_hw_free(&play) && a->transport_running);
		assert(!ua_pcm_close(&play) && !a->transport_running && transport_stops == 1);
		assert(!a->mkii_mute_stopped && a->transport_gen == 1);
	}

	/* Explicit adapters prepare playback twice, then capture twice. */
	configure(&play, gen);
	prepare(&play, gen);
	src[0][0] = 0x12340000;
	assert(!copy(&play, pos.hw_ptr, 1, 0));
	configure(&rec, gen);
	prepare(&rec, gen);
	assert(!a->mkii_mute_stopped && !a->mkii_play_work.pending);
	assert(((u32 *)a->mkii_shadow)[pos.hw_ptr * P] == src[0][0]);
	quiet();

	/* An ioplug stop before START need not be a kernel trigger(STOP).
	 * Either way the next prepare must discard the abandoned prefill.
	 */
	if (kernel_stop)
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	assert(a->mkii_mute_stopped == kernel_stop && a->mkii_play_work.pending == kernel_stop);
	prepare(&play, gen);
	assert(!a->mkii_play_work.pending && a->mkii_mute_stopped == kernel_stop);
	/* One marker and zero padding cover the first period check. */
	src[0][0] = 0x56780000;
	assert(!copy(&play, pos.hw_ptr, 1024, 0));
	assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_START));
	assert(a->running_subs == BIT(UA_DIR_REC) && a->period_timer_running);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	assert(a->running_subs == 3 && a->mkii_play_work.pending);
	ua.mkii_panel_sample_ns = ktime_get_boottime_ns();
	assert(!duplex());
	quiet();
	first = cursor + 56; /* one 48-frame poll plus FRAME_CFG */
	drain();
	for (unsigned int f = 0; f < N; f++)
		for (int c = 0; c < P; c++) {
			u32 expected = f == first && !c ? src[0][0] : 0;
			assert(cpu[f][c] == expected && bus[f][c] == expected);
		}
	cursor += 512;
	ua_period_check(a, &rec, UA_DIR_REC, cursor, false);
	ua_period_check(a, &play, UA_DIR_PLAY, cursor, false);
	assert(a->pstats.elapsed[0][UA_DIR_REC] == 1 && a->pstats.elapsed[0][UA_DIR_PLAY] == 1);
	assert(a->transport_gen == gen && a->transport_running && !a->pstats.stops);
	assert(a->mkii_play_ready && a->mkii_mute_stopped == kernel_stop);
	assert(duplex() == (!prior_close && !kernel_stop));

	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	assert(a->mkii_mute_stopped && !a->pstats.stops);
	assert(a->running_subs == BIT(UA_DIR_REC) && a->period_timer_running);
	drain();
	quiet();
	assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_STOP));
	assert(!a->running_subs && !a->period_timer_running);
	assert(!ua_pcm_hw_free(&rec) && !ua_pcm_close(&rec));
	assert(a->transport_running && !a->rec_sub && a->play_sub == &play && transport_stops == gen - 1);
	assert(!ua_pcm_hw_free(&play) && a->transport_running);
	assert(!ua_pcm_close(&play) && !a->transport_running && !ua.mkii_pcm_open);
	assert(!a->stream_rate[0] && !a->stream_rate[1] && !ua_read(&ua, UA_REG_AX_CONTROL));
	assert(starts == gen && transport_stops == gen && a->transport_gen == gen && !writes);
	assert(!a->pstats.stops && !xrun_stops && !ua.mkii_pcm_failed && a->mkii_mute_stopped);
	quiet();
	free(a->mkii_shadow);
	pthread_mutex_destroy(&a->lock);
	pthread_mutex_destroy(&a->timer_lock);
	pthread_mutex_destroy(&a->mkii_silence_lock);
	memset(&ua, 0, sizeof(ua));
}

int main(void)
{
	prepared_lifetime(false, false);
	prepared_lifetime(false, true);
	prepared_lifetime(true, false);
	prepared_lifetime(true, true);
	return 0;
}
#else
int main(void)
{
	setup();

	/* Leave capture running as the FPGA loops over the playback ring. */
	assert(!ua_pcm_prepare(&rec));
	assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_START));
	panel_blocked = true;
	assert(ua_pcm_prepare(&play) == -EBUSY);
	assert(ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START) == -EPIPE);
	assert(!ua.mkii_pcm_failed && !a->mkii_shadow && a->running_subs == 1);
	panel_blocked = false;
	fail_alloc = true;
	assert(ua_pcm_prepare(&play) == -ENOMEM);
	assert(ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START) == -EPIPE);
	assert(!a->mkii_shadow && !a->dma_sem && !ua.lock);
	assert(!ua.mkii_pcm_failed && a->running_subs == 1);
	fail_alloc = false;
	assert(!ua_pcm_prepare(&play));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	drain();
	faults();
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	assert(bus[3][0] && a->mkii_play_work.pending && a->running_subs == 1);
	drain();
	quiet();
	assert(copy(&play, 0, 1, 0) == -EPIPE);

	/* Release a full prefill that never reached START. */
	assert(!ua_pcm_prepare(&play));
	/* Distinguish every frame and channel, including left and right at wrap. */
	for (int f = 0; f < N; f++)
		for (int c = 0; c < OUT; c++)
			src[f][c] = 1 + f * OUT + c;
	assert(!copy(&play, 0, N, 0));
	/* Even a stale wakeup cannot publish before START. */
	ua_mkii_play_work(&a->mkii_play_work);
	quiet();
	assert(!ua_pcm_hw_free(&play));
	quiet();
	prefill();

	/* The PCM does not advertise RESUME. Suspend requires a new prepare. */
	assert(!ua_pcm_prepare(&play));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_SUSPEND));
	assert(a->mkii_play_work.pending && copy(&play, 0, 1, 0) == -EPIPE);
	assert(!ua_pcm_prepare(&play));
	assert(!a->mkii_play_work.pending && !copy(&play, 0, 1, 0));

	/* A queued STOP must not clear the next generation. */
	assert(!ua_pcm_prepare(&play));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	assert(!ua_pcm_prepare(&play));
	assert(!copy(&play, 0, 1, 0));
	drain();
	quiet();
	running_clear(false);
	running_clear(true);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	drain();
	assert(bus[0][0] == src[0][0]);
	racing_stop(&play);
	assert(!ua_pcm_prepare(&play) && !copy(&play, 0, 1, 0));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	drain();
	racing_stop(&rec);
	racing_start();
	for (int mapped = 1; mapped >= 0; --mapped) {
		a->io_map_active = mapped;
		live_silence();
	}
	a->io_map_active = true;
	cancel_writer();
	change_map();
	assert(a->running_subs == 1);
	prepare_result = -EIO;
	assert(ua_pcm_prepare(&play) == -EIO);
	assert(copy(&play, 0, 1, 0) == -EPIPE);
	assert(ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START) == -EPIPE);

	/* Releasing capture or a different model must leave playback alone. */
	assert(ua.mkii_pcm_failed && ua_pcm_prepare(&play) == -EIO);
	ua.mkii_pcm_failed = false; /* New probe. */
	prepare_result = 0;
	assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_STOP));
	assert(!ua_pcm_hw_free(&rec));
	assert(!ua_pcm_prepare(&play));
	assert(!copy(&play, 0, 1, 0));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	drain();
	assert(!ua_pcm_prepare(&rec) && bus[0][0]);
	assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_START));
	assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_STOP));
	assert(!ua_pcm_hw_free(&rec));
	assert(!a->mkii_play_work.pending && bus[0][0]);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	assert(!ua_pcm_hw_free(&play));
	quiet();
	moving_ring();
	ua.mkii_duplex = false;
	for (int dsps = 1; dsps <= 4; dsps *= 2) {
		ua.device_type = dsps == 2 ? 0x91 : UA_DEV_APOLLO_TWIN_MKII;
		ua.num_dsps = dsps;
		assert(!ua_pcm_prepare(&play));
		assert(!copy(&play, 0, 1, 0) && bus[0][0]);
		assert(copy(&play, 0, 1, 1) == -EFAULT && bus[0][0]);
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
		assert(ua_pcm_pointer(&play) == 1064);
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
		assert(!a->mkii_play_work.pending);
		a->stream_rate[UA_DIR_PLAY] = 48000;
		assert(!ua_pcm_hw_free(&play));
		assert(!a->stream_rate[UA_DIR_PLAY] && bus[0][0]);
	}

	/* Removal bars access to the device. STOP still retires the stream. */
	ua.device_type = UA_DEV_APOLLO_TWIN_MKII;
	ua.num_dsps = 2;
	ua.mkii_duplex = true;
	assert(!ua_pcm_prepare(&play));
	assert(!copy(&play, 0, 1, 0));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	atomic_store(&ua.shutdown, 1);
	drain();
	quiet();
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	assert(a->mkii_play_stopped && !a->running_subs && !a->mkii_play_work.pending);
	assert(copy(&play, 0, 1, 0) == -ENODEV);
	free(a->mkii_shadow);
	return 0;
}
#endif
