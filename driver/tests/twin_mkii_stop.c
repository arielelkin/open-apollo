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
#define UA_SAMPLE_BYTES 4
#define UA_DMA_BUF_SIZE 0x400000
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
typedef uint32_t u32;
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
	int stream_rate[2];
	unsigned int play_channels, rec_channels, buf_frame_size;
	char *play_buf, *rec_buf;
	struct ua_dma_ring play_ring, rec_ring;
	struct ua_chan_map chan_map[2];
	bool io_map_active, rec_debug_done;
	bool dma_test_active, connected, dsp_service_running, transport_running;
/* split */
static struct ua_device ua;
static struct ua_audio *a = &ua.audio;
static void quiet(void);
static int programs;
static void ua_audio_program_sg(struct ua_device *u)
{
	assert(u->lock && !a->dma_sem && !a->mkii_play_sem);
	if (u->device_type == UA_DEV_APOLLO_TWIN_MKII && u->num_dsps == 2) {
		assert(a->mkii_play_stopped && !a->mkii_play_work.pending);
		assert(!a->mkii_staging && !a->mkii_writer);
		if (a->mkii_shadow)
			for (size_t i = 0; i < UA_MAX_BUF_FRAMES * UA_MAX_CHANNELS * UA_SAMPLE_BYTES; ++i)
				assert(!a->mkii_shadow[i]);
		quiet();
	}
	programs++;
}
#define ua_audio_preinit_dma(u) (-ENODEV)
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
enum { UA_REG_FPGA_REV, UA_REG_AX_SAMPLE_POS };
static u32 revision = 1;
#define ua_read(u, reg) ((reg) == UA_REG_FPGA_REV ? revision : 17U)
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
static void (*on_sync)(void);
static atomic_bool playback_sync;
static void ua_dma_ring_sync(struct device *d, struct ua_dma_ring *r,
			     size_t off, size_t len, bool out)
{
	assert(a->dma_sem && d == &ua.pdev->dev && off + len <= r->bytes);
	assert(out == (r == &a->play_ring));
	if (out)
		assert(!atomic_exchange(&playback_sync, true));
	if (on_sync)
		on_sync();
	memcpy((out ? r->device : r->cpu) + off,
	       (out ? r->cpu : r->device) + off, len);
	if (out)
		atomic_store(&playback_sync, false);
}
#define dev_info_ratelimited(...) ((void)0)
#define dev_err(...) ((void)0)
#define ua_pause_clear(u,r) ((void)0)
#define ua_dsp_service_start(u) ((void)0)
static int prepare_result;
static int ua_pcm_prepare_locked(struct ua_device *u, struct snd_pcm_substream *s)
{
	assert(u->lock && !a->dma_sem);
	return prepare_result;
}
/* callbacks */
enum { N = 8192, P = 46, R = 34, OUT = 10, IN = 16 };
static u32 cpu[N + 1][P], bus[N][P], input[N][R], adc[N][R];
static u32 src[N][OUT], dst[N][IN];
static struct snd_pcm_status pos;
static struct snd_pcm_runtime pr = { OUT, N, &pos }, cr = { IN, N, &pos };
static struct snd_pcm_substream play = { &ua, 0, &pr }, rec = { &ua, 1, &cr };
static void drain(void)
{
	if (!a->mkii_play_work.pending) return;
	a->mkii_play_work.pending = false;
	ua_mkii_play_work(&a->mkii_play_work);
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

static void *reprogram(void *unused)
{
	mutex_lock(&ua.lock);
	assert(!ua_audio_reprogram_dma(&ua));
	mutex_unlock(&ua.lock);
	return NULL;
}

static void recovery(void)
{
	pthread_t writer, reset;

	/* Recoverable PCI error. STOP and release cannot touch the bus during
	 * shutdown. The same pages will be armed again before capture resumes.
	 */
	assert(!ua_pcm_prepare(&play));
	assert(!copy(&play, 0, N, 0));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	drain();
	assert(bus[0][0] && bus[N-1][0]);
	atomic_store(&ua.shutdown, 1);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_STOP));
	assert(!ua_pcm_hw_free(&play));
	assert(bus[0][0] && !a->mkii_play_work.pending);
	atomic_store(&ua.shutdown, 0);
	mutex_lock(&ua.lock);
	assert(!ua_audio_reprogram_dma(&ua) && programs == 1);
	mutex_unlock(&ua.lock);
	assert(!ua_pcm_prepare(&rec));
	assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_START));
	drain();
	quiet();

	/* A START awaiting publication must not survive the reset either. */
	assert(!ua_pcm_prepare(&play));
	assert(!copy(&play, 0, 1, 0));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	assert(a->mkii_play_work.pending);
	mutex_lock(&ua.lock);
	assert(!ua_audio_reprogram_dma(&ua) && programs == 2);
	mutex_unlock(&ua.lock);
	assert(!a->mkii_staging && !a->mkii_play_work.pending);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	drain();
	quiet();

	/* A live write stalled in userspace must never commit to recovered
	 * DMA. Clear live samples first, then drain the writer before SG.
	 */
	assert(!ua_pcm_prepare(&play));
	assert(!copy(&play, 0, 1, 0));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	drain();
	assert(bus[0][0]);
	writer = stall_copy(&play);
	atomic_store(&ua.shutdown, 1);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	atomic_store(&ua.shutdown, 0);
	atomic_store(&waiting_for_writer, false);
	assert(!pthread_create(&reset, NULL, reprogram, NULL));
	while (!atomic_load(&waiting_for_writer))
		sched_yield();
	quiet();
	assert(programs == 2 && a->mkii_play_stopped);
	finish_copy(writer, -EPIPE);
	assert(!pthread_join(reset, NULL) && programs == 3);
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
	assert(ua_pcm_pointer(&play) == 17);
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
	assert(ua_pcm_pointer(&rec) == 17);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	assert(a->running_subs == 1 && a->period_timer_running);
}

int main(void)
{
	struct pci_dev pci = {};
	ua.pdev = &pci;
	ua.device_type = UA_DEV_APOLLO_TWIN_MKII;
	ua.num_dsps = 2;
	atomic_store(&permit, 1);
	pthread_mutex_init(&a->timer_lock, NULL);
	pthread_mutex_init(&a->mkii_silence_lock, NULL);
	a->buf_frame_size = N;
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

	/* Leave capture running as the FPGA loops over the playback ring. */
	assert(!ua_pcm_prepare(&rec));
	assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_START));
	fail_alloc = true;
	assert(ua_pcm_prepare(&play) == -ENOMEM);
	assert(ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START) == -EPIPE);
	assert(!a->mkii_shadow && !a->dma_sem && !ua.lock);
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
	recovery();
	change_map();
	assert(a->running_subs == 1);
	prepare_result = -EIO;
	assert(ua_pcm_prepare(&play) == -EIO);
	assert(copy(&play, 0, 1, 0) == -EPIPE);
	assert(ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START) == -EPIPE);

	/* Releasing capture or a different model must leave playback alone. */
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
	for (int dsps = 1; dsps <= 4; dsps *= 2) {
		ua.device_type = dsps == 2 ? 0x91 : UA_DEV_APOLLO_TWIN_MKII;
		ua.num_dsps = dsps;
		assert(!ua_pcm_prepare(&play));
		assert(!copy(&play, 0, 1, 0) && bus[0][0]);
		assert(copy(&play, 0, 1, 1) == -EFAULT && bus[0][0]);
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
		assert(ua_pcm_pointer(&play) == 17);
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
		assert(!a->mkii_play_work.pending);
		a->stream_rate[UA_DIR_PLAY] = 48000;
		assert(!ua_pcm_hw_free(&play));
		assert(!a->stream_rate[UA_DIR_PLAY] && bus[0][0]);
		mutex_lock(&ua.lock);
		assert(!ua_audio_reprogram_dma(&ua) && bus[0][0]);
		mutex_unlock(&ua.lock);
	}

	/* Removal bars access to the device. STOP still retires the stream. */
	ua.device_type = UA_DEV_APOLLO_TWIN_MKII;
	ua.num_dsps = 2;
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
