// SPDX-License-Identifier: GPL-2.0-only
/*
 * The daemon owns the two PCM workers. Losing either ends this session.
 *
 * desktop.c handles the independent PipeWire clock.
 * Only MON L/R may ever receive playback data.
 */
#include "pcm.h"
#include "desktop.h"
#include <pipewire/pipewire.h>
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

#define SECOND 1000000000ULL
struct graph {
    struct pw_main_loop *main_loop;
    struct desktop *desktop;
    struct pw_loop *loop;
    struct spa_source *input;
    int supervisor;
    uint64_t deadline, last;
    uint64_t captured, queued, written;
    uint64_t pull_ns, empty_ns, send_ns;
    size_t read_offset;
    bool ready, failed, requested;
    int32_t capture[DESKTOP_FRAMES][2];
    int32_t playback[DESKTOP_FRAMES][OUTPUTS];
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
        pw_main_loop_quit(g->main_loop);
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

/* ALSA's watermark indicates room for more data, not an underrun. A
 * graph callback and a request can arrive in either order. While the
 * queued audio plays, keep one outstanding request for the next block. */
static void playback_ready(void *data, uint64_t count)
{
    struct graph *g = data;
    (void)count;
    if (!g->requested || !supervised(g))
        return;
    int result = desktop_playback(g->desktop, g->playback);
    if (result == -EAGAIN) {
        if (!g->empty_ns)
            g->empty_ns = now(CLOCK_MONOTONIC);
        return;
    }
    size_t size = sizeof(g->playback);
    if (result < 0) {
        bool streaming;
        const char *why = desktop_check(g->desktop, &streaming);
        fail(g, why ? why : "invalid desktop MON queue");
        return;
    }
    g->send_ns = now(CLOCK_MONOTONIC);
    if (send(STDOUT_FILENO, g->playback, size, MSG_DONTWAIT | MSG_NOSIGNAL) != (ssize_t)size) {
        fail(g, "desktop playback handoff");
        return;
    }
    g->requested = false;
    g->queued++;
}

static void playback_request(void *data, int fd, uint32_t mask)
{
    struct graph *g = data;
    uint64_t completed;
    if (!supervised(g))
        return;
    if (mask & (SPA_IO_ERR | SPA_IO_HUP) || !g->ready || g->requested ||
        recv(fd, &completed, sizeof(completed), MSG_TRUNC | MSG_DONTWAIT) != sizeof(completed) ||
        completed != g->queued) {
        fail(g, "lost desktop playback");
        return;
    }
    g->written = completed;
    g->pull_ns = now(CLOCK_MONOTONIC);
    g->empty_ns = g->send_ns = 0;
    g->requested = true;
    playback_ready(g, 0);
}

static void input_ready(void *data, int fd, uint32_t mask)
{
    struct graph *g = data;
    if (!supervised(g))
        return;
    if (mask & (SPA_IO_ERR | SPA_IO_HUP) || !g->ready) {
        fail(g, "lost capture or graph period");
        return;
    }
    size_t block = sizeof(g->capture);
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
    g->read_offset = 0;
    const char *why = desktop_capture(g->desktop, &g->capture[0][0], g->last);
    if (why)
        fail(g, why);
    else
        g->captured++;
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
    const char *why = desktop_check(g->desktop, &streaming);
    if (why) {
        fail(g, why);
        return;
    }
    if (!g->ready) {
        if (!streaming) {
            if (t - g->last > 8 * SECOND)
                fail(g, "graph startup timeout");
            return;
        }
        g->ready = true;
        g->last = t;
        if (pw_loop_update_io(g->loop, g->input, SPA_IO_IN) < 0) {
            fail(g, "desktop capture startup");
            return;
        }
    }
    if (!streaming || t - g->last > (g->captured ? SECOND / 2 : 5 * SECOND)) {
        fail(g, "lost audio clock");
        return;
    }
    uint64_t status[2] = {t, g->written};
    if (send(g->supervisor, status, sizeof(status), MSG_DONTWAIT | MSG_NOSIGNAL) != sizeof(status))
        fail(g, "cannot report progress");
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
        return run_pcm(capture);
    }
    if (argc != 5 || strcmp(argv[2], "--unity") || strcmp(argv[3], "--desktop") ||
        !nonblocking_pipe(STDIN_FILENO) || !packet_socket(STDOUT_FILENO))
        return EXIT_FAILURE;
    long fd = strtol(argv[1], &end, 10);
    if (*end || fd < 3 || fd > INT_MAX || !packet_socket(fd))
        return EXIT_FAILURE;
    long gate = strtol(argv[4], &end, 10);
    if (*end || gate < 3 || gate > INT_MAX || gate == fd || !packet_socket(gate))
        return EXIT_FAILURE;
    g.supervisor = fd;
    signal(SIGPIPE, SIG_IGN);
    pw_init(&argc, &argv);
    g.main_loop = pw_main_loop_new(NULL);
    if (!g.main_loop)
        return EXIT_FAILURE;
    g.loop = pw_main_loop_get_loop(g.main_loop);
    struct spa_source *event = pw_loop_add_event(g.loop, playback_ready, &g);
    if (!event || !(g.desktop = desktop_open(g.loop, gate, event)))
        return EXIT_FAILURE;
    g.input = pw_loop_add_io(g.loop, STDIN_FILENO, 0, false, input_ready, &g);
    struct spa_source *timer = pw_loop_add_timer(g.loop, tick, &g);
    struct timespec interval = {0, 100000000};
    if (!g.input || !timer ||
        !pw_loop_add_io(g.loop, STDOUT_FILENO, SPA_IO_IN, false, playback_request, &g) ||
        !pw_loop_add_io(g.loop, g.supervisor, SPA_IO_IN, false, heartbeat, &g) ||
        pw_loop_update_timer(g.loop, timer, &interval, &interval, false) < 0)
        return EXIT_FAILURE;
    /* Begin the one-second startup grace only when the loop can accept
     * replies. No deadlines are queued while the process loads or starts. */
    g.last = now(CLOCK_BOOTTIME);
    if (send(g.supervisor, "OAU1", 4, MSG_DONTWAIT | MSG_NOSIGNAL) != 4)
        return EXIT_FAILURE;
    pw_main_loop_run(g.main_loop);
    return EXIT_FAILURE;
}
