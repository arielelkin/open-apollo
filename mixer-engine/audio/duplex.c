// SPDX-License-Identifier: GPL-2.0-only
/*
 * The daemon owns the PCM workers. Losing a worker ends this session.
 *
 * One capture period drives each cycle of the private graph. In the
 * desktop graph, desktop.c handles the independent PipeWire clock.
 * Only MON L/R may ever receive playback data.
 */
#include "pcm.h"
#include "desktop.h"
#include <pipewire/pipewire.h>
#include <spa/param/audio/format-utils.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "The stereo bridge requires little-endian PCM"
#endif

enum { BACKLOG = 3, PREFILL = RING / FRAMES };
#define SECOND 1000000000ULL
#define PERIOD (FRAMES * SECOND / RATE)

struct graph {
    struct pw_main_loop *main;
    struct desktop *desktop;
    struct pw_loop *loop;
    struct pw_stream *line, *monitor;
    struct spa_source *input, *output, *pace;
    struct spa_io_position *position;
    int supervisor;
    uint64_t deadline, last, earliest;
    uint64_t cycles, captured, queued, written;
    uint64_t pull_ns, empty_ns, send_ns;
    unsigned silence;
    size_t read_offset, write_offset;
    bool unity, priming, ready, failed, requested;
    int32_t capture[FRAMES][INPUTS];
    int32_t playback[BACKLOG][FRAMES][OUTPUTS];
};

static uint64_t now(clockid_t clock)
{
    struct timespec t;
    if (clock_gettime(clock, &t) < 0)
        _exit(EXIT_FAILURE);
    return t.tv_sec * SECOND + t.tv_nsec;
}

static void fail(struct graph *g, const char *reason)
{
    if (!g->failed) {
        g->failed = true;
        close(STDOUT_FILENO);
        /* Last accepted pull. Its index matches completed_periods on a
         * failed write, but a failed watermark precedes the next pull.
         * The main loop owns these stamps. Never log in an RT callback. */
        if (g->pull_ns)
            fprintf(stderr, "Desktop pull period=%llu received_ns=%llu empty_ns=%llu send_ns=%llu\n",
                    (unsigned long long)g->written, (unsigned long long)g->pull_ns,
                    (unsigned long long)g->empty_ns, (unsigned long long)g->send_ns);
        fprintf(stderr, "Stereo session stopped (%s) after %llu playback periods\n", reason,
                (unsigned long long)g->written);
        pw_main_loop_quit(g->main);
    }
}

/* The supervisor sends short absolute CLOCK_BOOTTIME deadlines, so queued
 * messages cannot keep playback alive if the supervisor stalls or exits. */
static bool supervised(struct graph *g)
{
    if (!g->failed && now(CLOCK_BOOTTIME) < g->deadline)
        return true;
    fail(g, "supervisor timeout");
    return false;
}

static void heartbeat(void *data, int fd, uint32_t mask)
{
    struct graph *g = data;
    uint64_t deadline;
    ssize_t n = recv(fd, &deadline, sizeof(deadline), MSG_TRUNC | MSG_DONTWAIT);
    uint64_t t = now(CLOCK_BOOTTIME);
    /* The supervisor closes this socket first on an orderly shutdown. */
    if (mask & SPA_IO_HUP) {
        fail(g, "supervisor channel closed");
        return;
    }
    if ((mask & SPA_IO_ERR) || n != sizeof(deadline) ||
        (g->deadline && t >= g->deadline) || deadline <= t || deadline <= g->deadline ||
        deadline - t > SECOND) {
        fail(g, "invalid or expired supervisor heartbeat");
        return;
    }
    g->deadline = deadline;
}

/* A Linux pipe can be smaller than one 81920-byte playback period. Hold a
 * bounded number of whole blocks and retain the exact partial-write offset. */
static void flush(struct graph *g)
{
    static const char zero[sizeof(g->playback[0])] = {0};
    while ((g->silence || g->written < g->queued) && supervised(g)) {
        const size_t bytes = sizeof(g->playback[0]);
        const char *block = g->silence ? zero : (const char *)g->playback[g->written % BACKLOG];
        ssize_t n = write(STDOUT_FILENO, block + g->write_offset, bytes - g->write_offset);
        if (n < 0 && errno == EINTR)
            continue;
        if (n < 0 && errno == EAGAIN) {
            if (pw_loop_update_io(g->loop, g->output, SPA_IO_OUT) < 0)
                fail(g, "cannot track playback");
            return;
        }
        if (n <= 0) {
            fail(g, "playback write");
            return;
        }
        g->write_offset += n;
        if (g->write_offset == bytes) {
            if (g->silence)
                g->silence--;
            else
                g->written++;
            g->write_offset = 0;
        }
    }
    if (pw_loop_update_io(g->loop, g->output, 0) < 0)
        fail(g, "cannot pause playback polling");
}

static void output_ready(void *data, int fd, uint32_t mask)
{
    struct graph *g = data;
    (void)fd;
    if (mask & (SPA_IO_ERR | SPA_IO_HUP))
        fail(g, "lost playback pipe");
    else
        flush(g);
}

/* ALSA's watermark indicates room for more data, not an underrun. A
 * graph callback and a request can arrive in either order. While the
 * queued audio plays, keep one outstanding request for the next block. */
static void playback_ready(void *data, uint64_t count)
{
    struct graph *g = data;
    (void)count;
    if (!g->requested || !supervised(g))
        return;
    int result = desktop_playback(g->desktop, g->playback[0]);
    if (result == -EAGAIN) {
        if (!g->empty_ns)
            g->empty_ns = now(CLOCK_MONOTONIC);
        return;
    }
    size_t size = DESKTOP_FRAMES * sizeof(g->playback[0][0]);
    if (result < 0) {
        bool streaming;
        const char *why = desktop_check(g->desktop, &streaming);
        fail(g, why ? why : "invalid desktop MON queue");
        return;
    }
    g->send_ns = now(CLOCK_MONOTONIC);
    if (send(STDOUT_FILENO, g->playback[0], size, MSG_DONTWAIT | MSG_NOSIGNAL) != (ssize_t)size) {
        fail(g, "desktop playback handoff");
        return;
    }
    g->requested = false;
    g->queued++;
}

static void playback_request(void *data, int fd, uint32_t mask)
{
    struct graph *g = data;
    struct oa_insert_start request;
    if (!supervised(g))
        return;
    ssize_t n = recv(fd, &request, sizeof(request), MSG_TRUNC | MSG_DONTWAIT);
    bool start = !g->queued && n == sizeof(request) && desktop_insert_lead(g->desktop, request.lead);
    if (mask & (SPA_IO_ERR | SPA_IO_HUP) || !g->ready || g->requested ||
        (!start && n != sizeof(request.completed)) || request.completed != g->queued) {
        fail(g, "lost desktop playback");
        return;
    }
    g->written = request.completed;
    g->pull_ns = now(CLOCK_MONOTONIC);
    g->empty_ns = g->send_ns = 0;
    g->requested = true;
    playback_ready(g, 0);
}

static struct spa_data *stereo_buffer(struct pw_buffer *b)
{
    if (!b || !b->buffer || b->buffer->n_datas != 1)
        return NULL;
    struct spa_data *d = b->buffer->datas;
    if (!d || !d->chunk || !d->data || d->maxsize < FRAMES * 8 ||
        (uintptr_t)d->data % _Alignof(int32_t))
        return NULL;
    return d;
}

static void on_monitor(void *data)
{
    struct graph *g = data;
    struct pw_buffer *b;
    while (supervised(g) && (b = pw_stream_dequeue_buffer(g->monitor))) {
        struct spa_data *d = stereo_buffer(b);
        if (!d || d->chunk->size != FRAMES * 8 || d->chunk->stride != 8 || d->chunk->offset % 8 ||
            d->chunk->offset > d->maxsize - FRAMES * 8 ||
            (d->chunk->flags & SPA_CHUNK_FLAG_CORRUPTED)) {
            fail(g, "invalid monitor buffer");
            return;
        }
        const int32_t *src = SPA_MEMBER(d->data, d->chunk->offset, const int32_t);
        bool empty = d->chunk->flags & SPA_CHUNK_FLAG_EMPTY;
        if (g->priming) {
            for (size_t i = 0; !empty && i < FRAMES * 2; i++) {
                if (src[i]) {
                    fail(g, "unexpected audio before startup");
                    return;
                }
            }
            g->priming = false;
            g->ready = true;
            g->last = now(CLOCK_BOOTTIME);
            /* SAMPLE_POS runs from PREPARE. Fill the entire ALSA ring
             * with silence so START never waits for the capture clock.
             * A late pair of capture periods then has two periods of
             * headroom less the offset between the two PREPAREs.
             * No padding after startup and no credit for pad as progress. */
            g->silence = PREFILL;
            flush(g);
        } else {
            if (!g->ready || g->queued + 1 != g->cycles || g->captured != g->cycles ||
                g->queued - g->written >= BACKLOG) {
                fail(g, "monitor period out of sequence");
                return;
            }
            int32_t(*dst)[OUTPUTS] = g->playback[g->queued % BACKLOG];
            const int divisor = g->unity ? 1 : TEST_DIVISOR;
            for (size_t i = 0; i < FRAMES; i++) {
                dst[i][0] = empty ? 0 : src[2 * i] / divisor;
                dst[i][1] = empty ? 0 : src[2 * i + 1] / divisor;
            }
            g->queued++;
            flush(g);
        }
        if (pw_stream_queue_buffer(g->monitor, b) < 0 ||
            pw_loop_update_io(g->loop, g->input, SPA_IO_IN) < 0) {
            fail(g, "monitor handoff");
            return;
        }
    }
}

static void on_line(void *data)
{
    struct graph *g = data;
    if (!supervised(g))
        return;
    struct pw_buffer *b = pw_stream_dequeue_buffer(g->line);
    struct spa_data *d = stereo_buffer(b);
    if (!d || b->requested != FRAMES ||
        (!g->priming && (!g->ready || g->cycles != g->captured + 1))) {
        fail(g, "invalid LINE buffer or period");
        return;
    }
    int32_t *dst = d->data;
    for (size_t i = 0; i < FRAMES; i++) {
        dst[2 * i] = g->capture[i][0];
        dst[2 * i + 1] = g->capture[i][1];
    }
    d->chunk->flags = 0;
    d->chunk->offset = 0;
    d->chunk->stride = 8;
    d->chunk->size = FRAMES * 8;
    b->size = FRAMES;
    if (!g->priming)
        g->captured++;
    if (pw_stream_queue_buffer(g->line, b) < 0)
        fail(g, "LINE handoff");
}

static void io_changed(void *data, uint32_t id, void *area, uint32_t size)
{
    struct graph *g = data;
    if (id == SPA_IO_Position)
        g->position = size >= sizeof(struct spa_io_position) ? area : NULL;
}

static void drive(void *data, uint64_t expirations)
{
    struct graph *g = data;
    (void)expirations;
    struct spa_io_position *pos = g->position;
    if (!supervised(g))
        return;
    if (!pw_stream_is_driving(g->line) || !pos || pos->clock.target_duration != FRAMES ||
        pos->clock.target_rate.num != 1 || pos->clock.target_rate.denom != RATE) {
        fail(g, "graph clock, rate or block size changed");
        return;
    }
    /* Capture can wake up with two periods already available. Completing
     * the MON callback does not mean every LINE client has read its input.
     * Space catch-up cycles at least half a quantum apart. Normal periods
     * still follow capture directly and the graph can catch up at 2x. */
    uint64_t t = now(CLOCK_MONOTONIC);
    if (t < g->earliest) {
        struct timespec due = {g->earliest / SECOND, g->earliest % SECOND};
        if (pw_loop_update_timer(g->loop, g->pace, &due, NULL, true) < 0)
            fail(g, "cannot schedule capture period");
        return;
    }
    g->earliest = t + PERIOD / 2;
    pos->clock.nsec = t;
    pos->clock.rate = pos->clock.target_rate;
    pos->clock.position += pos->clock.duration;
    pos->clock.duration = FRAMES;
    pos->clock.rate_diff = 1.0;
    pos->clock.next_nsec = pos->clock.nsec + PERIOD;
    if (pw_stream_trigger_process(g->line) < 0)
        fail(g, "cannot advance the graph");
}

static void input_ready(void *data, int fd, uint32_t mask)
{
    struct graph *g = data;
    if (!supervised(g))
        return;
    if (mask & (SPA_IO_ERR | SPA_IO_HUP) || !g->ready || (!g->desktop && g->cycles != g->queued) ||
        g->cycles != g->captured) {
        fail(g, "lost capture or graph period");
        return;
    }
    size_t block = g->desktop ? DESKTOP_FRAMES * 2 * sizeof(int32_t) : sizeof(g->capture);
    while (g->read_offset < block) {
        ssize_t n =
            read(fd, (char *)g->capture + g->read_offset, block - g->read_offset);
        if (n < 0 && errno == EINTR)
            continue;
        if (n < 0 && errno == EAGAIN)
            return;
        if (n <= 0) {
            fail(g, "capture read");
            return;
        }
        g->read_offset += n;
    }
    g->last = now(CLOCK_BOOTTIME);
    g->cycles++;
    g->read_offset = 0;
    if (g->desktop) {
        const char *why = desktop_capture(g->desktop, &g->capture[0][0], g->last);
        if (why) {
            fail(g, why);
            return;
        }
        g->captured++;
        return;
    }
    if (pw_loop_update_io(g->loop, g->input, 0) < 0) {
        fail(g, "cannot pause capture polling");
        return;
    }
    drive(g, 0);
}

static void tick(void *data, uint64_t expirations)
{
    struct graph *g = data;
    (void)expirations;
    const uint64_t t = now(CLOCK_BOOTTIME);
    if (!g->deadline && t - g->last < SECOND)
        return;
    if (!supervised(g))
        return;
    bool streaming;
    if (g->desktop) {
        const char *why = desktop_check(g->desktop, &streaming);
        if (why) {
            fail(g, why);
            return;
        }
        if (streaming && !g->ready) {
            g->ready = true;
            g->last = t;
            if (pw_loop_update_io(g->loop, g->input, SPA_IO_IN) < 0)
                fail(g, "desktop capture startup");
        }
    } else {
        streaming = pw_stream_get_state(g->line, NULL) == PW_STREAM_STATE_STREAMING &&
                    pw_stream_get_state(g->monitor, NULL) == PW_STREAM_STATE_STREAMING &&
                    pw_stream_is_driving(g->line);
    }
    if (!g->ready) {
        /* Let PipeWire negotiate the first cycle on silence before reading
         * a single capture period. Some versions skip the first LINE callback. */
        if (streaming && !g->priming) {
            g->priming = true;
            drive(g, 0);
        } else if (t - g->last > 8 * SECOND)
            fail(g, "graph startup timeout");
        return;
    }
    if (!streaming || t - g->last > (g->cycles ? SECOND / 2 : 5 * SECOND)) {
        fail(g, "lost audio clock");
        return;
    }
    uint64_t status[2] = {t, g->written};
    if (send(g->supervisor, status, sizeof(status), MSG_DONTWAIT | MSG_NOSIGNAL) != sizeof(status))
        fail(g, "cannot report progress");
}

static void state_changed(void *data, enum pw_stream_state old, enum pw_stream_state state,
                          const char *error)
{
    struct graph *g = data;
    (void)old;
    (void)error;
    if (state == PW_STREAM_STATE_ERROR || (g->ready && state != PW_STREAM_STATE_STREAMING))
        fail(g, "audio endpoint lost");
}

static const struct pw_stream_events source_events = {PW_VERSION_STREAM_EVENTS,
                                                      .state_changed = state_changed,
                                                      .io_changed = io_changed, .process = on_line};
static const struct pw_stream_events sink_events = {
    PW_VERSION_STREAM_EVENTS, .state_changed = state_changed, .process = on_monitor};

static struct pw_stream *endpoint(struct graph *g, bool source)
{
    const char *name = source ? "oa_line" : "oa_monitor";
    struct pw_properties *props = pw_properties_new(
        PW_KEY_MEDIA_CLASS, source ? "Audio/Source" : "Audio/Sink", PW_KEY_NODE_NAME, name,
        PW_KEY_NODE_DESCRIPTION, source ? "Apollo Twin MkII LINE 1/2" : "Apollo Twin MkII MON L/R",
        PW_KEY_NODE_GROUP, "oa_duplex", PW_KEY_NODE_ALWAYS_PROCESS, "true", PW_KEY_NODE_WANT_DRIVER,
        "true", PW_KEY_NODE_AUTOCONNECT, "false", PW_KEY_NODE_LATENCY, "2048/48000",
        PW_KEY_NODE_RATE, "1/48000", PW_KEY_PRIORITY_DRIVER, "32000", "audio.channels", "2",
        "audio.position", "[ FL FR ]", NULL);
    if (!props)
        return NULL;
    struct pw_stream *s =
        pw_stream_new_simple(g->loop, name, props, source ? &source_events : &sink_events, g);
    if (!s)
        return NULL;
    uint8_t space[1024];
    struct spa_pod_builder b = SPA_POD_BUILDER_INIT(space, sizeof(space));
    const struct spa_pod *params[] = {spa_format_audio_raw_build(
        &b, SPA_PARAM_EnumFormat,
        &SPA_AUDIO_INFO_RAW_INIT(.format = SPA_AUDIO_FORMAT_S32_LE, .channels = 2, .rate = RATE,
                                 .position = {SPA_AUDIO_CHANNEL_FL, SPA_AUDIO_CHANNEL_FR}))};
    if (!params[0] ||
        pw_stream_connect(s, source ? PW_DIRECTION_OUTPUT : PW_DIRECTION_INPUT, PW_ID_ANY,
                          PW_STREAM_FLAG_MAP_BUFFERS | PW_STREAM_FLAG_DONT_RECONNECT |
                              (source ? PW_STREAM_FLAG_DRIVER : 0),
                          params, 1) < 0) {
        pw_stream_destroy(s);
        return NULL;
    }
    return s;
}

static bool is_pipe(int fd)
{
    struct stat st;
    return fstat(fd, &st) == 0 && S_ISFIFO(st.st_mode);
}

static bool nonblocking_pipe(int fd)
{
    int flags = fcntl(fd, F_GETFL);
    return flags >= 0 && is_pipe(fd) && fcntl(fd, F_SETFL, flags | O_NONBLOCK) == 0;
}

static bool packet_socket(int fd)
{
    int type;
    socklen_t len = sizeof(type);
    return getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &len) == 0 && type == SOCK_SEQPACKET;
}

int main(int argc, char **argv)
{
    static struct graph g;
    char *end;
    if (argc < 2 || !geteuid())
        return EXIT_FAILURE;
    if (argc == 2 && (!strcmp(argv[1], "--desktop-capture") ||
                      !strcmp(argv[1], "--desktop-playback"))) {
        bool capture = !strcmp(argv[1], "--desktop-capture");
        if (!getenv("ALSA_CONFIG_PATH") ||
            !(capture ? is_pipe(STDOUT_FILENO) : packet_socket(STDIN_FILENO)))
            return EXIT_FAILURE;
        return run_pcm(capture, !capture, true);
    }
    /* Only the desktop owner opts in, at startup, for both playback stages. */
    bool desktop = argc == 5 && !strcmp(argv[3], "--desktop");
    g.unity = (argc == 3 || desktop) && !strcmp(argv[2], "--unity");
    if (argc != 2 && !g.unity)
        return EXIT_FAILURE;
    if (!strcmp(argv[1], "--capture") || !strcmp(argv[1], "--playback")) {
        bool capture = !strcmp(argv[1], "--capture");
        if (desktop || (capture && g.unity) || !getenv("ALSA_CONFIG_PATH") ||
            !is_pipe(capture ? STDOUT_FILENO : STDIN_FILENO))
            return EXIT_FAILURE;
        return run_pcm(capture, g.unity, false);
    }
    if (!nonblocking_pipe(STDIN_FILENO) ||
        !(desktop ? packet_socket(STDOUT_FILENO) : nonblocking_pipe(STDOUT_FILENO)))
        return EXIT_FAILURE;
    long fd = strtol(argv[1], &end, 10);
    if (*end || fd < 3 || fd > INT_MAX || !packet_socket(fd))
        return EXIT_FAILURE;
    g.supervisor = fd;
    signal(SIGPIPE, SIG_IGN);
    pw_init(&argc, &argv);
    g.main = pw_main_loop_new(NULL);
    if (!g.main)
        return EXIT_FAILURE;
    g.loop = pw_main_loop_get_loop(g.main);
    if (desktop) {
        long gate = strtol(argv[4], &end, 10);
        if (*end || gate < 3 || gate > INT_MAX || gate == fd || !packet_socket(gate))
            return EXIT_FAILURE;
        struct spa_source *event = pw_loop_add_event(g.loop, playback_ready, &g);
        if (!event || !(g.desktop = desktop_open(g.loop, gate, event)))
            return EXIT_FAILURE;
    } else {
        g.line = endpoint(&g, true);
        g.monitor = endpoint(&g, false);
    }
    g.input = pw_loop_add_io(g.loop, STDIN_FILENO, 0, false, input_ready, &g);
    g.output = pw_loop_add_io(g.loop, STDOUT_FILENO, desktop ? SPA_IO_IN : 0, false,
                              desktop ? playback_request : output_ready, &g);
    g.pace = pw_loop_add_timer(g.loop, drive, &g);
    struct spa_source *timer = pw_loop_add_timer(g.loop, tick, &g);
    struct timespec interval = {0, 100000000};
    if ((!desktop && (!g.line || !g.monitor)) || !g.input || !g.output || !g.pace || !timer ||
        !pw_loop_add_io(g.loop, g.supervisor, SPA_IO_IN, false, heartbeat, &g) ||
        pw_loop_update_timer(g.loop, timer, &interval, &interval, false) < 0)
        return EXIT_FAILURE;
    /* Begin the one-second startup grace only when the loop can accept
     * replies. No deadlines are queued while the process loads or starts. */
    g.last = now(CLOCK_BOOTTIME);
    if (send(g.supervisor, g.unity ? "OAU1" : "OA01", 4, MSG_DONTWAIT | MSG_NOSIGNAL) != 4)
        return EXIT_FAILURE;
    pw_main_loop_run(g.main);
    return EXIT_FAILURE;
}
