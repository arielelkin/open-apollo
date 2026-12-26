// SPDX-License-Identifier: GPL-2.0-only
/* Host-only adapter appended to the driver callback test fixture.
 * Each ALSA helper has one mocked device image. The processes share the
 * clock but not kernel locks. Shared teardown is exercised in the driver's
 * pthread harness, not here. Never issue a system ioctl or load a module.
 */
#include <fcntl.h>
#include <inttypes.h>
#include <limits.h>
static struct snd_pcm_substream *channel;
static uint64_t base_frame, offered, consumed, started_at, publish_at;
static int endpoint = -1;
static bool started, published;
static uint32_t next_frames[N][2], observed[N][OUT], raw[N][IN];
static const int physical_slots[IN] = {0,  1,  26, 27, 18, 19, 20, 21,
                                       16, 17, 28, 29, 30, 31, 32, 33};
static void trace(const char *phase, uint64_t t)
{
    fprintf(stderr,
            "ADAPTER %s %s t=%" PRIu64 " ring=%" PRIu64 " copied=%" PRIu64 " played=%" PRIu64 "\n",
            channel == &play ? "MON" : "LINE", phase, t, (base_frame + t) % N, offered, consumed);
    fflush(stderr);
}
void qa_open(int capture, uint64_t origin)
{
    assert(geteuid() != 0 && !channel && endpoint == -1);
    channel = capture ? &rec : &play;
    endpoint =
        capture ? open("line.raw", O_RDONLY | O_NOFOLLOW | O_CLOEXEC)
                : open("monitor.raw", O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    assert(endpoint >= 0);
    init_image();
    ua.mkii_test = true;
    a->transport_running = true;
    assert(!ua_pcm_prepare(channel));
    base_frame = origin;
    sample_pos = origin % N;
    assert(!ua_pcm_ioctl(channel, SNDRV_PCM_IOCTL1_RESET, NULL));
    assert(channel->runtime->status->hw_ptr == origin % N);
    trace("prepare", 0);
}
static unsigned ring(uint64_t f) { return (base_frame + f) % N; }
/* Read the simulated DMA bus for each elapsed frame, including the
 * pre-START interval and any START-to-worker delay. No clock reset. */
static void render_until(uint64_t until)
{
    assert(channel == &play && consumed <= until);
    if (started && until >= offered) {
        trace("underrun", until);
        abort();
    }
    while (consumed < until) {
        if (started && !published && consumed >= publish_at) {
            drain();
            assert(!a->mkii_staging && !a->mkii_play_stopped);
            published = true;
            trace("publish", consumed);
        }
        size_t n = min(until - consumed, (uint64_t)N);
        if (started && !published)
            n = min(n, publish_at - consumed);
        for (size_t j = 0; j < n; ++j) {
            uint64_t frame = consumed + j;
            unsigned f = ring(frame);
            uint32_t exp[P] = {0};
            if (frame < offered) {
                exp[0] = next_frames[frame % N][0];
                exp[1] = next_frames[frame % N][1];
            }
            if (!published && (exp[0] || exp[1])) {
                trace("late-first-audio", frame);
                abort();
            }
            if (memcmp(exp, bus[f], sizeof(exp))) {
                trace("wrong-device-sample", frame);
                abort();
            }
            memcpy(observed[j], bus[f], sizeof(*observed));
        }
        assert(write(endpoint, observed, n * sizeof(*observed)) ==
               (ssize_t)(n * sizeof(*observed)));
        consumed += n;
    }
}
void qa_begin(uint64_t elapsed)
{
    assert(channel && !started);
    if (channel == &play) {
        assert(offered == N && elapsed < N && a->mkii_staging);
        render_until(elapsed);
        publish_at = elapsed + WORKER_LAG;
        assert(publish_at < N);
    }
    sample_pos = ring(elapsed);
    assert(!ua_pcm_trigger(channel, SNDRV_PCM_TRIGGER_START));
    started = true;
    started_at = elapsed;
    trace("start", elapsed);
}
unsigned qa_pointer(uint64_t elapsed)
{
    assert(started && elapsed >= started_at);
    if (channel == &play)
        render_until(elapsed);
    sample_pos = ring(elapsed);
    snd_pcm_uframes_t pos = ua_pcm_pointer(channel);
    assert(pos == sample_pos);
    return (pos + N - base_frame % N) % N;
}
void qa_move(uint64_t elapsed, void *buf, unsigned n)
{
    assert(n && n <= N);
    if (channel == &play) {
        render_until(elapsed);
        assert(offered + n <= consumed + N);
        memcpy(src, buf, n * sizeof(*src));
        for (unsigned j = 0; j < n; ++j) {
            for (unsigned k = 0; k < OUT; ++k) {
                int32_t x = src[j][k];
                assert(k < 2 ? x >= -(1 << 25) && x <= 1 << 25 : !x);
            }
            next_frames[(offered + j) % N][0] = src[j][0];
            next_frames[(offered + j) % N][1] = src[j][1];
        }
        assert(!copy(&play, ring(offered), n, 0));
    } else {
        assert(started && elapsed >= offered + n && elapsed - offered <= N);
        assert(read(endpoint, raw, n * sizeof(*raw)) == (ssize_t)(n * sizeof(*raw)));
        for (unsigned j = 0; j < n; ++j) {
            unsigned f = ring(offered + j);
            for (unsigned k = 0; k < R; ++k)
                adc[f][k] = 0xe56789ab;
            for (unsigned k = 0; k < IN; ++k)
                adc[f][physical_slots[k]] = raw[j][k];
        }
        assert(!copy(&rec, ring(offered), n, 0));
        assert(!memcmp(raw, dst, n * sizeof(*dst)));
        memcpy(buf, dst, n * sizeof(*dst));
    }
    offered += n;
}
void qa_drop(uint64_t elapsed)
{
    if (!started)
        return;
    if (channel == &play)
        render_until(elapsed);
    assert(!ua_pcm_trigger(channel, SNDRV_PCM_TRIGGER_STOP));
    drain();
    assert(!a->running_subs && !a->period_timer_running);
    assert(!ua_pcm_hw_free(channel));
    if (channel == &play) {
        for (int i = 0; i < N; ++i)
            for (int j = 0; j < P; ++j)
                assert(!bus[i][j] && !cpu[i][j]);
    }
    started = false;
    trace("stop", elapsed);
}
void qa_close(void)
{
    if (channel) {
        assert(!started);
        assert(!close(endpoint));
        free(a->mkii_prefill);
        trace("close", consumed);
    }
}
