// SPDX-License-Identifier: GPL-2.0-only
/* Kernel stand-ins only. test_twin_mkii_pcm.py inserts production callbacks. */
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
#define UA_CHAN_NO_SLOT 255
#define BIT_ULL(n) (1ULL << (n))
#define min(x,y) ((x) < (y) ? (x) : (y))
#define frames_to_bytes(rt,n) ((rt)->channels * 4 * (n))
#define container_of(p,t,m) ((t *)((char *)(p) - offsetof(t,m)))
#define atomic64_or(v,p) (*(p) |= (v))
#define dev_dbg(d,...) do { if (0) fprintf(stderr, __VA_ARGS__); } while (0)
#define SNDRV_PCM_POS_XRUN ((snd_pcm_uframes_t)-1)
#define test_bit(n,p) (*(p) & (1UL << (n)))
#define ua_period_irq_stale(a,d) false
static unsigned int xrun_stops;
#define ua_err_count(u,e) (++xrun_stops)
#define mutex_lock(p) assert(++*(p) == 1)
#define mutex_unlock(p) assert(--*(p) == 0)
#include <pthread.h>
#include <stdatomic.h>
#include <sched.h>
static pthread_rwlock_t ring_lock = PTHREAD_RWLOCK_INITIALIZER;
static atomic_bool fault_wait, copying, clearing;
#define down_read(p) do { assert(!pthread_rwlock_rdlock(&ring_lock)); ++*(p); } while (0)
#define down_write(p) do { atomic_store(&clearing, true); \
	assert(!pthread_rwlock_wrlock(&ring_lock)); ++*(p); } while (0)
#define up_read(p) do { --*(p); assert(!pthread_rwlock_unlock(&ring_lock)); } while (0)
#define up_write up_read
#define down_read_trylock(p) (!pthread_rwlock_tryrdlock(&ring_lock) && ++*(p))
static bool fail_alloc;
#define vzalloc(n) (fail_alloc ? NULL : calloc(1,n))
typedef uint32_t u32;
typedef uint64_t u64;
struct device { int id; };
struct pci_dev { struct device dev; };
typedef unsigned short u16;
typedef unsigned char u8;
struct ua_chan_map { unsigned int channels; unsigned char slot[64]; unsigned int ch_id[64]; };
struct ua_dma_ring { char *cpu, *device; size_t bytes; };
struct iov_iter { char *p; size_t left; };
static bool capture_slot_trace = true;
/* split */
	char *mkii_prefill;
	bool mkii_staging;
	atomic_int dma_sem;
	int stream_rate[2];
	unsigned int play_channels, rec_channels, buf_frame_size;
	char *play_buf, *rec_buf;
	struct ua_dma_ring play_ring, rec_ring;
	struct ua_chan_map chan_map[2];
	bool io_map_active, rec_debug_done;
	bool dma_test_active, connected, dsp_service_running, transport_running;
	u64 capture_slots_seen;
/* split */
static struct ua_device ua;
static struct ua_audio *a = &ua.audio;
enum { UA_REG_FPGA_REV, UA_REG_AX_SAMPLE_POS };
static u32 revision, sample_pos;
static unsigned int reg_reads;
static u32 ua_read(struct ua_device *u, unsigned int reg)
{
	assert(u == &ua && reg <= UA_REG_AX_SAMPLE_POS);
	reg_reads++;
	return reg == UA_REG_FPGA_REV ? revision : sample_pos;
}
static pthread_t running_work;
static bool join_worker;
static atomic_bool in_sync, cancelling;
static void cancel_work_sync(struct work_struct *work)
{
	assert(ua.lock && work == &a->mkii_silence_work);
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
	if (atomic_load(&fault_wait)) {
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
static void ua_dma_ring_sync(struct device *d, struct ua_dma_ring *r,
			     size_t off, size_t len, bool out)
{
	assert(a->dma_sem && d == &ua.pdev->dev && off + len <= r->bytes);
	assert(out == (r == &a->play_ring));
	if (on_sync)
		on_sync();
	memcpy((out ? r->device : r->cpu) + off,
	       (out ? r->cpu : r->device) + off, len);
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
/* ALSA's RESET immediately after PREPARE sees an idle substream. */
#define SNDRV_PCM_IOCTL1_RESET 4
#define snd_pcm_lib_ioctl(a,b,c) (-EINVAL)
#define snd_pcm_running(s) false
#define snd_pcm_stream_lock_irqsave(s,f) ((f) = 0)
#define snd_pcm_stream_unlock_irqrestore(s,f) ((void)(f))
/* callbacks */
enum { N = 8192, P = 46, R = 34, OUT = 10, IN = 16 };
static u32 cpu[N + 1][P], bus[N][P], input[N][R], adc[N][R];
static u32 src[N][OUT], dst[N][IN];
static struct snd_pcm_status pos;
static struct snd_pcm_runtime pr = { OUT, N, &pos, 1, 0 }, cr = { IN, N, &pos, 1, 0 };
static struct snd_pcm_substream play = { &ua, 0, &pr }, rec = { &ua, 1, &cr };
static void stop_in_sync(void)
{
	on_sync = NULL;
	assert(a->dma_sem && !ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
}
static void stop_capture_in_sync(void)
{
	on_sync = NULL;
	assert(ua.lock && a->dma_sem && a->period_timer_running);
	assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_STOP));
}
static void pause_timer_in_sync(void)
{
	on_sync = NULL;
	assert(ua.lock && a->dma_sem && a->period_timer_running);
	a->period_timer_running = false;
	hrtimer_cancel(&a->period_timer);
}
static void drain(void)
{
	if (!a->mkii_silence_work.pending) return;
	a->mkii_silence_work.pending = false;
	ua_mkii_silence_work(&a->mkii_silence_work);
}
static int copy(struct snd_pcm_substream *s, int start, int count, int missing)
{
	int stride = s->runtime->channels * 4;
	struct iov_iter it = { s == &play ? (char *)src : (char *)dst,
			       count * stride - missing };
	return ua_pcm_copy(s, -1, start * stride, &it, count * stride);
}
static void *blocked_write(void *unused)
{
	assert(!copy(&play, 0, 1, 0));
	return NULL;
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
	assert(!copy(&play, 0, 1, 0) && bus[0][0]);
	drain();
	assert(bus[0][0] && !a->dma_sem && !ua.lock);
}
/* STOP during a user page fault. The worker must clear even the late frame. */
static void racing_stop(void)
{
	pthread_t writer, work;

	atomic_store(&fault_wait, true);
	atomic_store(&clearing, false);
	assert(!pthread_create(&writer, NULL, blocked_write, NULL));
	while (!atomic_load(&copying))
		sched_yield();
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	assert(!pthread_create(&work, NULL, worker, NULL));
	while (!atomic_load(&clearing))
		sched_yield();
	atomic_store(&fault_wait, false);
	assert(!pthread_join(writer, NULL));
	assert(!pthread_join(work, NULL));
}
static void faults(void)
{
	for (int mapped = 1; mapped >= 0; --mapped) {
		a->io_map_active = mapped;
		for (int cut = 1; cut <= 120; ++cut) {
			memset(cpu, 77, sizeof(cpu));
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
	assert(!ua_pcm_silence(&play, -1, (N-2)*40, 4*40));
	assert(!bus[N-2][P-1] && !bus[1][P-1] && bus[3][P-1]);
}
static void duplex(int frames, bool save)
{
	static unsigned int seed = 42;
	for (int t = 0; t < frames; ) {
		int n = min(frames - t, 1 + (int)(seed % 1920));
		for (int i = 0; i < n; ++i)
			for (int c = 0; c < OUT; ++c) {
				seed = seed * 1664525u + 1013904223u;
				src[i][c] = save ? (seed & 0x03ffff00u) - 0x02000000u : seed;
				if (!save && !i && c < 2)
					src[i][c] = c ? 0x7fffffffu : 0x80000000u;
			}
		assert(!copy(&play, t % N, n, 0));
		for (int i = 0; i < n; ++i) {
			int f = (t + i) % N;
			u32 expected[P] = {};
			for (int c = 0; c < OUT; ++c)
				expected[a->chan_map[1].slot[c]] = src[i][c];
			assert(!memcmp(bus[f], expected, sizeof(expected)));
			adc[f][0] = bus[f][0];
			adc[f][1] = bus[f][1];
			adc[f][26] = bus[f][1];
			adc[f][27] = bus[f][0];
		}
		assert(!copy(&rec, t % N, n, 0));
		for (int i = 0; i < n; ++i) {
			assert(dst[i][0] == src[i][0] && dst[i][1] == src[i][1]);
			assert(dst[i][2] == src[i][1] && dst[i][3] == src[i][0]);
			for (int c = 4; c < IN; ++c) assert(!dst[i][c]);
		}
		if (save) assert(fwrite(dst, sizeof(*dst), n, stdout) == (size_t)n);
		t += n;
	}
	assert(a->capture_slots_seen == (3ULL | (3ULL << 26)));
}
/* Vary start order, survivor and when deferred work runs. */
static void cycle(int round)
{
	struct snd_pcm_substream *first = round & 1 ? &rec : &play;
	struct snd_pcm_substream *last = round & 1 ? &play : &rec;
	struct snd_pcm_substream *leave = round & 2 ? &rec : &play;
	struct snd_pcm_substream *stay = round & 2 ? &play : &rec;
	unsigned int stops = a->mkii_stops;

	assert(!ua_pcm_prepare(first));
	assert(!ua_pcm_trigger(first, SNDRV_PCM_TRIGGER_START));
	assert(!ua_pcm_prepare(last));
	assert(!ua_pcm_trigger(last, SNDRV_PCM_TRIGGER_START));
	drain();
	duplex(48000 * 10, false);
	assert(ua.mkii_test);
	assert(!ua_pcm_trigger(leave, round & 1 ? SNDRV_PCM_TRIGGER_SUSPEND : SNDRV_PCM_TRIGGER_STOP));
	assert(a->mkii_stops == stops + 1);
	if (round & 4)
		drain();
	assert(!ua_pcm_hw_free(leave));
	assert(a->period_timer_running);
	if (stay == &rec) {
		assert(!copy(&rec, N-1, 2, 0));
		assert(!bus[0][0] && !bus[N-1][1]);
	} else {
		assert(bus[0][0]);
		assert(!copy(&play, N-1, 2, 0));
	}
	assert(!ua_pcm_trigger(stay, SNDRV_PCM_TRIGGER_STOP));
	assert(a->mkii_stops == stops + 2);
	assert(!ua_pcm_hw_free(stay));
	drain();
	assert(!a->running_subs && !a->dma_sem && !a->period_timer_running);
	for (int f = 0; f < N; ++f)
		for (int c = 0; c < P; ++c)
			assert(!bus[f][c] && !cpu[f][c]);
}
/* Feed the actual ten-channel PCM copy path from an isolated desktop
 * application. Check the device image after every transfer, including
 * ring wrap and a final partial block, and verify STOP silences both.
 */
static int desktop(const char *count)
{
	char *end;
	unsigned long frames = strtoul(count, &end, 10);
	if (!frames || frames > 48000 * 3600UL || *end ||
	    strspn(count, "0123456789") != strlen(count))
		return 2;
	ua.mkii_test = true;
	assert(!ua_pcm_prepare(&play));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	drain();
	int status = 0;
	for (unsigned long t = 0; t < frames; ) {
		int n = min(frames - t, 1920UL);
		size_t bytes = n * sizeof(*src);
		if (fread(src, 1, bytes, stdin) != bytes) {
			status = 3;
			break;
		}
		for (int i = 0; i < n; ++i) {
			for (int c = 0; c < OUT; ++c) {
				int32_t v = src[i][c];
				if ((v & 255) || v > (1 << 25) || v < -(1 << 25) ||
				    (c >= 2 && v))
					status = 4;
			}
		}
		if (status)
			break;
		assert(!copy(&play, t % N, n, 0));
		for (int i = 0; i < n; ++i) {
			u32 expected[P] = { src[i][0], src[i][1] };
			assert(!memcmp(bus[(t+i) % N], expected, sizeof(expected)));
		}
		t += n;
	}
	if (!status && (getchar() != EOF || ferror(stdin)))
		status = 5;
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	drain();
	assert(!ua_pcm_hw_free(&play));
	for (int f = 0; f < N; ++f)
		for (int c = 0; c < P; ++c)
			assert(!cpu[f][c] && !bus[f][c]);
	free(a->mkii_prefill);
	return status;
}

static void prepare_failures(void)
{
	unsigned int before;

	/* A transient busy return allows a later prepare. A lost
	 * device poisons both directions for the rest of the probe.
	 */
	ua.resume_pending = true;
	ua.lock = 1; /* Held by the resume worker. */
	assert(ua_pcm_prepare(&play) == -EBUSY && ua.lock && !reg_reads);
	ua.lock = 0;
	ua.resume_pending = false;
	a->dma_test_active = true;
	assert(ua_pcm_prepare(&rec) == -EBUSY && !ua.mkii_pcm_failed);
	a->dma_test_active = false;
	revision = UINT32_MAX;
	assert(ua_pcm_prepare(&rec) == -ENODEV && !ua.lock);
	before = reg_reads;
	revision = 1;
	assert(ua.mkii_pcm_failed && ua_pcm_prepare(&play) == -EIO);
	assert(!a->mkii_prefill && reg_reads == before && !ua.lock);
	ua.mkii_pcm_failed = false; /* new probe */
	fail_alloc = true;
	assert(ua_pcm_prepare(&play) == -ENOMEM);
	assert(ua.mkii_pcm_failed && !a->dma_sem && !ua.lock);
	before = reg_reads;
	assert(ua_pcm_prepare(&rec) == -EIO && reg_reads == before);
	ua.mkii_pcm_failed = fail_alloc = false;
	/* A client can ignore a failed prepare and try START again.
	 * No existing prefill may be published after either direction
	 * loses the device, with or without a playback retry.
	 */
	for (int capture = 0; capture <= 1; ++capture) {
		assert(!ua_pcm_prepare(&play));
		src[0][0] = 0x01000000;
		assert(!copy(&play, 0, 1, 0) && !bus[0][0]);
		revision = UINT32_MAX;
		assert(ua_pcm_prepare(capture ? &rec : &play) == -ENODEV);
		assert(ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START) == -EPIPE);
		revision = 1;
		assert(ua_pcm_prepare(&play) == -EIO);
		assert(copy(&play, 0, 1, 0) == -EPIPE);
		assert(ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START) == -EPIPE);
		assert(!a->running_subs && !a->mkii_silence_work.pending && !bus[0][0]);
		assert(!ua_pcm_hw_free(&play));
		ua.mkii_pcm_failed = false;
	}

	/* Capture prepared first must respect the same failed probe. */
	assert(!ua_pcm_prepare(&rec));
	revision = UINT32_MAX;
	assert(ua_pcm_prepare(&play) == -ENODEV);
	revision = 1;
	assert(ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_START) == -EPIPE);
	assert(!a->running_subs && !a->period_timer_running);
	ua.mkii_pcm_failed = false;

	/* An independent playback already running survives a capture error. */
	assert(!ua_pcm_prepare(&play));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	drain();
	prepare_result = -EIO;
	assert(ua_pcm_prepare(&rec) == -EIO && ua.mkii_pcm_failed);
	assert(!a->mkii_play_stopped && !copy(&play, 0, 1, 0) && bus[0][0]);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	assert(!ua_pcm_hw_free(&play) && !bus[0][0]);
	ua.mkii_pcm_failed = false;
	prepare_result = 0;
}

static void init_image(void)
{
	static struct pci_dev pci;
	static typeof(*ua.host) host;
	ua.host = &host;
	ua.pdev = &pci;
	ua.device_type = UA_DEV_APOLLO_TWIN_MKII;
	atomic_store(&permit, 1);
	pthread_mutex_init(&a->timer_lock, NULL);
	a->buf_frame_size = N;
	a->play_channels = P;
	a->rec_channels = R;
	a->play_buf = (char *)cpu;
	a->rec_buf = (char *)input;
	a->play_ring = (struct ua_dma_ring){ (char *)cpu, (char *)bus, sizeof(bus) };
	a->rec_ring = (struct ua_dma_ring){ (char *)input, (char *)adc, sizeof(input) };
	a->io_map_active = a->rec_debug_done = true;
	a->chan_map[0] = (struct ua_chan_map){ IN, { /* record */ }, { /* record IDs */ } };
	a->chan_map[1] = (struct ua_chan_map){ OUT, { /* playback */ }, { /* playback IDs */ } };
}

#ifndef PCM_CLOCK_PLUGIN
static void desktop_insert(unsigned int lanes)
{
	ua.host->mkii_virtual = lanes;
	ua.mkii_test = ua.host->mkii_desktop_insert = true;
	assert(!ua_pcm_prepare(&play));
	assert(!ua_pcm_prepare(&rec));
	for (int i = 0; i < 2; i++)
		for (int c = 0; c < OUT; c++)
			src[i][c] = i * 100 + c + 1;
	assert(!copy(&play, N-1, 2, 0));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	drain();
	assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_START));
	for (int i = 0; i < 2; i++) {
		int f = i ? 0 : N-1;
		u32 expected[P] = { src[i][0], src[i][1], [20] = src[i][4],
			[21] = lanes >= 2 ? src[i][5] : 0, [22] = lanes == 4 ? src[i][6] : 0,
			[23] = lanes == 4 ? src[i][7] : 0 };
		assert(!memcmp(bus[f], expected, sizeof(expected)));
		for (int slot = 0; slot < R; slot++)
			adc[f][slot] = 500 + slot + i * 100;
	}
	assert(!copy(&rec, N-1, 2, 0));
	for (int i = 0; i < 2; i++) {
		u32 offset = i * 100;
		assert(dst[i][0] == 500 + offset && dst[i][1] == 501 + offset);
		assert(dst[i][2] == 526 + offset && dst[i][3] == 527 + offset);
		assert(dst[i][4] == 518 + offset && dst[i][5] == 519 + offset);
		assert(dst[i][6] == 520 + offset && dst[i][7] == 521 + offset);
	}
	/* A stale layout never falls back to exposing linear slots. */
	for (int dir = 0; dir < 2; dir++) {
		struct ua_chan_map *map = &a->chan_map[dir];
		struct snd_pcm_substream *sub = dir == UA_DIR_PLAY ? &play : &rec;
		for (unsigned c = 0; c < (lanes == 4 ? map->channels : 4 + lanes); c++) {
			if (lanes != 4 && sub == &play && (c == 2 || c == 3))
				continue;
			map->ch_id[c] ^= 1;
			assert(copy(sub, N-1, 2, 0) == -EPIPE);
			map->ch_id[c] ^= 1;
			map->slot[c] ^= 1;
			assert(copy(sub, N-1, 2, 0) == -EPIPE);
			map->slot[c] ^= 1;
		}
		a->io_map_active = false;
		assert(copy(sub, N-1, 2, 0) == -EPIPE);
		a->io_map_active = true;
	}
	for (int c = 0; c < P; c++)
		assert(!bus[N-1][c] && !bus[0][c]);
	assert(!copy(&play, N-1, 2, 0) && bus[N-1][20] && bus[0][0]);
	assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_STOP));
	assert(copy(&play, 0, 1, 0) == -EPIPE);
	assert(ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_START) == -EPIPE);
	drain();
	for (int c = 0; c < P; c++)
		assert(!bus[N-1][c] && !bus[0][c]);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	drain();
	assert(!ua_pcm_hw_free(&play) && !ua_pcm_hw_free(&rec));
	free(a->mkii_prefill);
}

int main(int argc, char **argv)
{
	init_image();
	assert(ua_pcm_ioctl(&rec, SNDRV_PCM_IOCTL1_RESET, NULL) == -EINVAL);
	if (argc == 3 && !strcmp(argv[1], "desktop"))
		return desktop(argv[2]);
	if (argc == 2 && (!strcmp(argv[1], "insert") || !strcmp(argv[1], "dual") || !strcmp(argv[1], "four"))) {
		desktop_insert(!strcmp(argv[1], "four") ? 4 : !strcmp(argv[1], "dual") ? 2 : 1);
		return 0;
	}
	if (argc == 2 && !strcmp(argv[1], "prefill")) {
		/* Shared transport is running for capture. Model three laps
		 * before START and a caller that abandons its prefill.
		 */
		int exposed = 0;
		unsigned int before;

		ua.mkii_test = true;
		prepare_failures();
		/* Even a full-frame write must leave all physical slots silent. */
		ua.host->mkii_virtual = true;
		assert(!ua_pcm_prepare(&play));
		for (unsigned c = 0; c < OUT; c++)
			src[0][c] = c + 1;
		assert(!copy(&play, 0, 1, 0));
		assert(((u32 *)a->mkii_prefill)[20] == 5);
		a->io_map_active = false;
		assert(copy(&play, 0, 1, 0) == -EPIPE);
		assert(!((u32 *)a->mkii_prefill)[20]);
		a->io_map_active = true;
		a->chan_map[1].slot[4] = 0;
		assert(copy(&play, 0, 1, 0) == -EPIPE);
		a->chan_map[1].slot[4] = 20;
		assert(!copy(&play, 0, 1, 0));
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
		drain();
		for (unsigned c = 0; c < P; c++)
			assert(bus[0][c] == (c == 20 ? 5 : 0));
		/* Dropping the map after START must clear prior audio from
		 * the rejected span in both CPU and device ring images. */
		a->io_map_active = false;
		assert(copy(&play, 0, 1, 0) == -EPIPE);
		for (unsigned c = 0; c < P; c++)
			assert(!bus[0][c] && !cpu[0][c]);
		a->io_map_active = true;
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
		assert(!ua_pcm_hw_free(&play));
		memset(src[0], 0, sizeof(src[0]));
		ua.host->mkii_virtual = false;
		/* Playback prepare clears the ring while capture runs. A timer
		 * paused for reconfiguration must resume, but a capture STOP
		 * during the same window must leave the open transport idle.
		 */
		a->transport_running = true;
		assert(!ua_pcm_prepare(&rec));
		assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_START));
		on_sync = pause_timer_in_sync;
		assert(!ua_pcm_prepare(&play));
		assert(!on_sync && a->period_timer_running && a->period_timer);
		unsigned int stops = a->mkii_stops;
		on_sync = stop_capture_in_sync;
		assert(!ua_pcm_prepare(&play));
		assert(!on_sync && !a->running_subs && a->transport_running);
		assert(a->mkii_stops == stops + 1);
		assert(!a->period_timer_running && !a->period_timer);

		assert(!ua_pcm_prepare(&rec));
		assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_START));
		assert(!ua_pcm_prepare(&play));
		src[0][0] = 0x01000000;
		assert(!copy(&play, 0, 1, 0));
		for (int f = 0; f < 3 * N; ++f)
			exposed += bus[f % N][0] != 0;
		cpu[N][0] = 42; /* first word beyond the hardware ring */
		assert(!ua_pcm_hw_free(&play));
		assert(cpu[N][0] == 42 && copy(&play, 0, 1, 0) == -EPIPE);
		for (int f = 0; f < N; ++f)
			for (int c = 0; c < P; ++c)
				assert(!bus[f][c] && !cpu[f][c]);
		assert(a->running_subs == 1);
		assert(!ua_pcm_prepare(&play));
		assert(!copy(&play, 1, 1, 0));
		assert(!ua_pcm_prepare(&play));
		assert(!copy(&play, 2, 1, 0));
		assert(!copy(&play, 3, 1, 0));
		assert(!ua_pcm_silence(&play, -1, 3 * OUT * 4, OUT * 4));
		assert(!bus[2][0]);
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
		assert(!copy(&play, 4, 1, 0) && !bus[4][0]);
		assert(copy(&play, N-1, 2, 1) == -EFAULT);
		drain();
		assert(bus[4][0] == src[0][0] && !bus[N-1][0]);
		assert(!bus[0][0] && !bus[1][0] && bus[2][0] == src[0][0] && !bus[3][0]);
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
		drain();
		assert(!bus[2][0]);
		assert(!ua_pcm_prepare(&play));
		assert(!copy(&play, 0, 1, 0));
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
		sample_pos = N + 17;
		assert(ua_pcm_pointer(&play) == 17);
		down_write(&a->dma_sem);
		assert(!ua_pcm_silence(&play, -1, 0, OUT * 4));
		up_write(&a->dma_sem);
		drain();
		assert(!bus[0][0] && copy(&play, 0, 1, 0) == -EPIPE);
		before = reg_reads;
		assert(ua_pcm_pointer(&play) == SNDRV_PCM_POS_XRUN);
		assert(xrun_stops == 1 && reg_reads == before);
		assert(ua_pcm_pointer(&rec) == 17);
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
		assert(a->running_subs == (1UL << UA_DIR_REC) && a->period_timer_running);
		assert(ua_pcm_pointer(&play) == 17 && xrun_stops == 1);
		assert(!ua_pcm_prepare(&play));
		assert(!copy(&play, 0, 1, 0) && !bus[0][0]);
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
		assert(ua_pcm_pointer(&play) == 17);
		/* ALSA may ask for either position between hrtimer ticks. A
		 * failed read must never look like the last frame of the ring.
		 */
		assert(!a->irq_subs);
		sample_pos = N - 1;
		assert(ua_pcm_pointer(&rec) == N - 1);
		assert(ua_pcm_pointer(&play) == N - 1);
		sample_pos = UINT32_MAX;
		assert(ua_pcm_pointer(&rec) == SNDRV_PCM_POS_XRUN);
		assert(ua_pcm_pointer(&play) == SNDRV_PCM_POS_XRUN);
		assert(xrun_stops == 3);
		sample_pos = N + 17;
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
		drain();
		assert(!bus[0][0]);
		assert(!ua_pcm_prepare(&play));
		assert(!copy(&play, 0, 1, 0));
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
		on_sync = stop_in_sync;
		drain();
		assert(!on_sync && !bus[0][0] && a->mkii_play_stopped);
		drain();
		assert(!ua_pcm_hw_free(&play));
		assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_STOP));
		free(a->mkii_prefill);
		a->mkii_prefill = NULL;
		for (int round = 0; round < 4; ++round)
			cycle(round);
		free(a->mkii_prefill);
		printf("%d\n", exposed);
		return 0;
	}
	if (argc == 2 && !strcmp(argv[1], "soak")) {
		ua.mkii_test = true;
		for (int round = 0; round < 180; ++round)
			cycle(round);
		free(a->mkii_prefill);
		puts("180 duplex cycles, 86400000 frames per direction");
		return 0;
	}
	if (argc == 2 && !strcmp(argv[1], "raw")) {
		ua.mkii_test = true;
		assert(!ua_pcm_prepare(&play));
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
		drain();
		duplex(48000 * 20, true);
		assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
		assert(!ua_pcm_hw_free(&play));
		free(a->mkii_prefill);
		return 0;
	}
	/* Exercise the unchanged nonexperimental path separately. */
	revision = UINT32_MAX;
	assert(ua_pcm_prepare(&play) == -ENODEV && !ua.mkii_pcm_failed && !ua.lock);
	revision = 1;
	assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_START));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	duplex(48000 * 3, false);
	racing_stop();
	assert(a->running_subs == 1 && a->period_timer_running);
	for (int f = 0; f < N; ++f)
		for (int c = 0; c < P; ++c) assert(!bus[f][c] && !cpu[f][c]);
	assert(copy(&play, 0, 1, 0) == -EPIPE);
	prepare_result = -EIO;
	assert(ua_pcm_prepare(&play) == -EIO);
	assert(copy(&play, 0, 1, 0) == -EPIPE);
	prepare_result = 0;
	assert(!ua_pcm_prepare(&play));
	assert(!copy(&play, 0, 1, 0) && bus[0][0]);
	assert(!ua_pcm_prepare(&rec) && bus[0][0]);
	assert(!ua_pcm_prepare(&play) && !bus[0][0]);
	running_clear(false);
	running_clear(true);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_SUSPEND));
	assert(!a->mkii_stops);
	assert(a->mkii_silence_work.pending);
	assert(!ua_pcm_prepare(&play));
	assert(!copy(&play, 0, 1, 0));
	drain();
	assert(bus[0][0] && !a->mkii_silence_work.pending);
	assert(!ua_pcm_trigger(&rec, SNDRV_PCM_TRIGGER_STOP));
	assert(!a->mkii_silence_work.pending);
	faults();
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	assert(copy(&play, 0, 1, 0) == -EPIPE);
	assert(a->mkii_silence_work.pending && !ua_pcm_hw_free(&play));
	assert(!a->mkii_silence_work.pending && !bus[3][P-1]);
	assert(!ua_pcm_prepare(&play));
	assert(!ua.lock && !a->dma_sem);
	ua.device_type = 0x91;
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	a->mkii_play_stopped = true;
	sample_pos = 2 * N + 3;
	assert(ua_pcm_pointer(&play) == 3 && !xrun_stops);
	a->mkii_play_stopped = false;
	assert(!copy(&play, 0, 1, 0));
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	assert(!a->mkii_silence_work.pending && !a->mkii_play_stopped);
	assert(!ua_pcm_prepare(&play) && bus[0][0]);
	/* A different Apollo only releases the requested rate. */
	a->stream_rate[UA_DIR_PLAY] = a->stream_rate[UA_DIR_REC] = 48000;
	assert(!ua_pcm_hw_free(&rec));
	assert(!a->stream_rate[UA_DIR_REC] && a->stream_rate[UA_DIR_PLAY] && bus[0][0]);
	a->stream_rate[UA_DIR_REC] = 48000;
	assert(!ua_pcm_hw_free(&play));
	assert(!a->stream_rate[UA_DIR_PLAY] && a->stream_rate[UA_DIR_REC] && bus[0][0]);
	assert(!a->mkii_play_stopped && !a->dma_sem && !ua.lock);
	ua.device_type = UA_DEV_APOLLO_TWIN_MKII;
	a->play_buf = NULL;
	assert(!ua_pcm_hw_free(&play) && bus[0][0]);
	a->play_buf = (char *)cpu;
	assert(!ua_pcm_prepare(&play) && !bus[0][0]);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START));
	assert(!copy(&play, 0, 1, 0) && bus[0][0]);
	atomic_store(&ua.shutdown, 1);
	unsigned int reads_before_shutdown = reg_reads;
	assert(ua_pcm_pointer(&play) == SNDRV_PCM_POS_XRUN);
	assert(reg_reads == reads_before_shutdown);
	assert(!ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_STOP));
	assert(!ua_pcm_hw_free(&play) && bus[0][0] && !a->dma_sem && !ua.lock);
	assert(!a->mkii_silence_work.pending);
	assert(copy(&play, 0, 1, 0) == -ENODEV);
	assert(copy(&rec, 0, 1, 0) == -ENODEV);
	return 0;
}
#endif /* PCM_CLOCK_PLUGIN */
