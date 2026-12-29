// SPDX-License-Identifier: GPL-2.0-only
/* Local ALSA fixture for the S32_LE 10-out, 16-in Twin duplex profile.
 * Both processes see the same free-running 48 kHz clock. The hardware
 * pointer is sampled at PREPARE, so time spent prefilling before START
 * already consumes part of the 8192-frame ring.
 */
#include <alsa/asoundlib.h>
#include <alsa/pcm_external.h>
#include <stdint.h>
#include <string.h>
#include <time.h>
#include <sys/timerfd.h>
#include <unistd.h>
/* With the callback backend both PCMs use their own driver image.
 * The file-backed tests keep a lightweight clock for fault injection. */
#ifdef PCM_CLOCK_PLUGIN
void qa_open(int, uint64_t);
void qa_begin(uint64_t);
void qa_move(uint64_t, void *, unsigned);
unsigned qa_pointer(uint64_t);
void qa_drop(uint64_t);
void qa_close(void);
#endif

struct tick {
    snd_pcm_ioplug_t io;
    uint64_t origin;
    int batch;
    int late_pair;
    int running;
};
static uint64_t frame(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 48000 + (uint64_t)t.tv_nsec * 48000 / 1000000000;
}
static void mark(snd_pcm_ioplug_t *io, const char *what)
{
    FILE *f = fopen("pcm.calls", "a");
    if (f) {
        fprintf(f, "%c %s\n", io->stream == SND_PCM_STREAM_CAPTURE ? 'C' : 'P', what);
        fclose(f);
    }
}
static int params(snd_pcm_ioplug_t *io, snd_pcm_hw_params_t *hw)
{
    (void)hw;
    mark(io, "params");
    if (access("fault-params", F_OK) == 0)
        return -EINVAL;
    return 0;
}
static int begin(snd_pcm_ioplug_t *io)
{
    mark(io, "start");
    if (io->stream == SND_PCM_STREAM_PLAYBACK && access("fault-start", F_OK) == 0) {
        mark(io, "injected-start");
        return -EIO;
    }
    struct tick *s = io->private_data;
    struct itimerspec ts = {{0, 10000000}, {0, 10000000}};
    if (io->period_size != 2048) {
        /* Desktop workers can wake on absolute SAMPLE_POS crossings,
         * not on whole periods relative to PREPARE. Approximate the
         * driver's 1 ms polling with a half-tick observation delay. */
        ts.it_interval.tv_nsec = io->period_size * 1000000000ULL / 48000;
        ts.it_value.tv_nsec =
            (io->period_size - frame() % io->period_size) * 1000000000ULL / 48000 + 500000;
    }
    if (io->stream == SND_PCM_STREAM_PLAYBACK) {
        FILE *f = fopen("prefill.frames", "w");
        if (!f)
            return -errno;
        fprintf(f, "%llu\n", (unsigned long long)(frame() - s->origin));
        fclose(f);
    }
#ifdef PCM_CLOCK_PLUGIN
    qa_begin(frame() - s->origin);
#endif
    s->running = 1;
    return timerfd_settime(io->poll_fd, 0, &ts, NULL);
}
static int end(snd_pcm_ioplug_t *io)
{
    mark(io, "stop");
    struct tick *s = io->private_data;
#ifdef PCM_CLOCK_PLUGIN
    qa_drop(frame() - s->origin);
#endif
    const struct itimerspec ts = {{0, 0}, {0, 0}};
    s->running = 0;
    return timerfd_settime(io->poll_fd, 0, &ts, NULL);
}
static int prepare(snd_pcm_ioplug_t *io)
{
    struct tick *s = io->private_data;
    /* Exercise both join orders. Sample the live pointer at the end of
     * prepare as ua_pcm_ioctl does, never reset it at trigger time. */
    if ((io->stream == SND_PCM_STREAM_PLAYBACK) == (access("late-playback", F_OK) == 0))
        usleep(20000);
    s->running = 0;
    s->batch = io->stream == SND_PCM_STREAM_CAPTURE && access("batch-capture", F_OK) == 0;
    s->late_pair = s->batch && access("late-pair", F_OK) == 0;
    s->origin = frame();
    /* Compare LINE and MON sample indices even when PREPAREs are staggered. */
    char origin[48];
    snprintf(origin, sizeof(origin), "origin %llu", (unsigned long long)s->origin);
    mark(io, origin);
#ifdef PCM_CLOCK_PLUGIN
    qa_open(io->stream == SND_PCM_STREAM_CAPTURE, s->origin);
#endif
    mark(io, "prepare");
    return 0;
}
static snd_pcm_sframes_t pos(snd_pcm_ioplug_t *io)
{
    struct tick *s = io->private_data;
    uint64_t ticks;
    (void)!read(io->poll_fd, &ticks, sizeof(ticks));
    if (!s->running)
        return 0;
    if (io->stream == SND_PCM_STREAM_PLAYBACK && access("fault-stall", F_OK) == 0) {
        mark(io, "injected-stall");
        return 0;
    }
    /* A delayed playback worker spends the lead already in ALSA.
     * Exercise this separately from a delayed capture notification. */
    if (io->stream == SND_PCM_STREAM_PLAYBACK && io->period_size != 2048 &&
        !unlink("delay-output")) {
        usleep(1024 * 1000000ULL / 48000);
        mark(io, "late-output");
    }
    /* A late capture wakeup can expose two complete periods at once.
     * Start at a pair boundary, after normal playback prefill. */
    uint64_t elapsed = frame() - s->origin;
    /* A desktop PREPARE can land anywhere in a hardware period. Delay
     * the actual read notification rather than requiring a poll inside
     * a particular fraction of the period. Exercise the live path too. */
    if (s->late_pair && io->period_size != 2048 &&
        ((s->late_pair == 1 && elapsed >= 70 * io->period_size) ||
         (s->late_pair == 2 && !unlink("delay-active")))) {
        /* Three quarters of a period at startup. During the continuous
         * stereo signal, delay a paired wake by a full desktop quantum.
         * The hardware clock advances throughout both stalls. */
        unsigned delay = s->late_pair == 1 ? 3 * io->period_size / 4 : 1024;
        usleep(delay * 1000000ULL / 48000);
        mark(io, s->late_pair++ == 1 ? "late-pair" : "late-active");
        elapsed = frame() - s->origin;
    }
    /* Playback has a 20 ms head start in this case. Report the pair
     * ending at period 70 three quarters of a period late. The device
     * keeps running and both periods must subsequently be delivered. */
    if (s->late_pair && io->period_size == 2048 && elapsed >= 70 * io->period_size &&
        elapsed < 70 * io->period_size + 3 * io->period_size / 4) {
        if (s->late_pair == 1) {
            mark(io, "late-pair");
            s->late_pair = 2;
        }
        elapsed = 68 * io->period_size;
    }
    if (s->batch && elapsed >= 16 * io->period_size)
        elapsed -= elapsed % (2 * io->period_size);
#ifdef PCM_CLOCK_PLUGIN
    return qa_pointer(elapsed);
#else
    return elapsed % io->buffer_size;
#endif
}
static snd_pcm_sframes_t move(snd_pcm_ioplug_t *io, const snd_pcm_channel_area_t *a,
                              snd_pcm_uframes_t offset, snd_pcm_uframes_t size)
{
    /* A single suspend event catches implicit resume-and-retry paths. */
    const char *fault =
        io->stream == SND_PCM_STREAM_PLAYBACK ? "fault-suspend-p" : "fault-suspend-c";
    if (access("no-transfer", F_OK) == 0) {
        mark(io, "unexpected-transfer");
        return -EIO;
    }
    /* A readi/writei may use several transfers. After any progress ALSA
     * returns the partial count instead of a later transfer error. Inject
     * once at the start of a call so the worker actually sees ESTRPIPE. */
    if (!offset && access(fault, F_OK) == 0 && unlink(fault) == 0) {
        mark(io, "injected-suspend");
        return -ESTRPIPE;
    }
    if (io->stream == SND_PCM_STREAM_PLAYBACK && access("fault-xrun", F_OK) == 0) {
        mark(io, "injected-xrun");
        return -EPIPE;
    }
    if (io->stream == SND_PCM_STREAM_PLAYBACK && access("fault-gone", F_OK) == 0) {
        mark(io, "injected-gone");
        return -ENODEV;
    }
    if (a[0].step != 32 * io->channels || a[0].first != 0)
        return -EINVAL;
    char *buf = (char *)a[0].addr + offset * 4 * io->channels;
#ifdef PCM_CLOCK_PLUGIN
    struct tick *s = io->private_data;
    qa_move(frame() - s->origin, buf, size);
#else
    if (io->stream == SND_PCM_STREAM_CAPTURE)
        memset(buf, 0, size * 4 * io->channels);
#endif
    return size;
}
static int finish(snd_pcm_ioplug_t *io)
{
    mark(io, "close");
#ifdef PCM_CLOCK_PLUGIN
    qa_close();
#endif
    close(io->poll_fd);
    free(io->private_data);
    return 0;
}
static const snd_pcm_ioplug_callback_t cb = {.start = begin,
                                             .stop = end,
                                             .prepare = prepare,
                                             .hw_params = params,
                                             .pointer = pos,
                                             .transfer = move,
                                             .close = finish};
SND_PCM_PLUGIN_DEFINE_FUNC(oafixture)
{
    struct tick *s = calloc(1, sizeof(*s));
    int err;
    unsigned channels = stream == SND_PCM_STREAM_PLAYBACK ? 10 : 16;
    (void)root;
    (void)conf;
    if (!s)
        return -ENOMEM;
    s->io =
        (snd_pcm_ioplug_t){.version = SND_PCM_IOPLUG_VERSION,
                           .name = "Offline 48kHz PCM",
                           .flags = SND_PCM_IOPLUG_FLAG_MONOTONIC,
                           .poll_fd = timerfd_create(CLOCK_MONOTONIC, TFD_CLOEXEC | TFD_NONBLOCK),
                           .poll_events = POLLIN,
                           .callback = &cb,
                           .private_data = s};
    if (s->io.poll_fd < 0) {
        err = -errno;
        free(s);
        return err;
    }
    err = snd_pcm_ioplug_create(&s->io, name, stream, mode);
    if (err < 0) {
        finish(&s->io);
        return err;
    }
    const unsigned period = access("desktop-pcm", F_OK) == 0 ? 256 : 2048;
    const unsigned params[] = {
        SND_PCM_ACCESS_RW_INTERLEAVED, SND_PCM_FORMAT_S32_LE, channels, 48000,
        period * 4 * channels,         8192 * 4 * channels,   8192 / period};
    for (unsigned i = 0; i < sizeof(params) / sizeof(params[0]); i++) {
        err = snd_pcm_ioplug_set_param_list(&s->io, i, 1, &params[i]);
        if (err < 0) {
            snd_pcm_ioplug_delete(&s->io);
            return err;
        }
    }
    mark(&s->io, "open");
    *pcmp = s->io.pcm;
    return 0;
}
SND_PCM_PLUGIN_SYMBOL(oafixture);
