// SPDX-License-Identifier: GPL-2.0-only
/* Exercise the actual handoffs with local sockets, no server or PCM. */
#undef NDEBUG
#include <assert.h>
#include <pipewire/pipewire.h>
#define pw_stream_dequeue_buffer(stream) NULL
#include "../../audio/desktop.c"
#undef pw_stream_dequeue_buffer
#include "../../audio/pcm.c"
#define main bridge_main
#include "../../audio/duplex.c"
#undef main

static void capture(void)
{
    struct desktop d = {0};
    int32_t raw[DESKTOP_FRAMES * INPUTS], out[DESKTOP_FRAMES * 2];
    d.line.owner = &d;
    for (unsigned i = 0; i < DESKTOP_FRAMES * INPUTS; i++)
        raw[i] = i + 1;
    select_inputs(raw, DESKTOP_FRAMES);
    for (unsigned i = 0; i < DESKTOP_FRAMES; i++) {
        assert(raw[i * 2] == (int)(i * INPUTS + 1));
        assert(raw[i * 2 + 1] == (int)(i * INPUTS + 2));
    }
    assert(!desktop_capture(&d, raw, 1));
    d.enabled = true;
    on_line(&d.line);
    assert(!d.error);
    unsigned pad = line_reserve(DESKTOP_FRAMES);
    for (unsigned n = 0; n < pad; n += DESKTOP_FRAMES)
        assert(!desktop_capture(&d, raw, 2));
    assert(pop(&d.line, out, DESKTOP_FRAMES, 2) == 0);
    for (unsigned i = 0; i < DESKTOP_FRAMES * 2; i++)
        assert(!out[i]);
    assert(!desktop_capture(&d, raw, 3));
    assert(pop(&d.line, out, DESKTOP_FRAMES, 2) == (int)pad);
    assert(!memcmp(raw, out, sizeof(out)));
    /* The next request can jump from 256 to 1024 on client exit. */
    int32_t full[DESKTOP_QUANTUM * 2];
    assert(pop(&d.line, full, DESKTOP_QUANTUM, 2) == (int)(pad - DESKTOP_QUANTUM));
    d.enabled = false;
    on_line(&d.line);
    assert(!d.error);
    d.enabled = true;
    on_line(&d.line);
    assert(d.error && !strcmp(d.error, "missing desktop LINE buffer"));
    while (pop(&d.line, out, DESKTOP_FRAMES, 2) > 0)
        ;
    assert(pop(&d.line, out, DESKTOP_FRAMES, 2) == -EAGAIN);
}

static void playback(struct pw_loop *loop)
{
    struct desktop d = {0};
    int32_t block[DESKTOP_FRAMES][OUTPUTS], stereo[DESKTOP_FRAMES * 2];
    d.monitor.owner = &d;
    memset(block, 1, sizeof(block));
    assert(!desktop_playback(&d, block));
    for (unsigned i = 0; i < DESKTOP_FRAMES; i++) {
        stereo[2 * i] = INT32_MAX;
        stereo[2 * i + 1] = INT32_MIN;
    }
    d.enabled = d.monitor.primed = true;
    assert(desktop_playback(&d, block) == -EAGAIN);
    for (unsigned n = 0; n <= RING; n += DESKTOP_FRAMES) {
        assert(push(&d.monitor, stereo, DESKTOP_FRAMES, 2) == 0);
        assert(!desktop_playback(&d, block));
        assert(validate(&block[0][0], DESKTOP_FRAMES) == 1);
        for (unsigned i = 0; i < DESKTOP_FRAMES; i++)
            assert(block[i][0] == INT32_MAX && block[i][1] == INT32_MIN);
    }
    for (unsigned i = 2; i < OUTPUTS; i++) {
        block[DESKTOP_FRAMES - 1][i] = 1;
        assert(validate(&block[0][0], DESKTOP_FRAMES) == -ERANGE);
        block[DESKTOP_FRAMES - 1][i] = 0;
    }
    /* Losing the owner's socket disables audio even with queued data. */
    struct graph g = {.desktop = &d};
    int fd[2];
    assert(socketpair(AF_UNIX, SOCK_SEQPACKET, 0, fd) == 0);
    d.loop = loop;
    d.owner = pw_loop_add_io(loop, fd[0], SPA_IO_IN, false, owner_ready, &d);
    d.data_ready = pw_loop_add_event(loop, playback_ready, &g);
    assert(d.owner && d.data_ready);
    close(fd[1]);
    owner_ready(&d, fd[0], SPA_IO_HUP);
    assert(d.closed && !d.enabled);
    pw_loop_destroy_source(loop, d.data_ready);
    assert(push(&d.monitor, stereo, DESKTOP_FRAMES, 2) == 0);
    assert(!desktop_playback(&d, block));
    for (unsigned i = 0; i < DESKTOP_FRAMES; i++)
        for (unsigned j = 0; j < OUTPUTS; j++)
            assert(!block[i][j]);
}

static void supervision(void)
{
    struct graph g = {0};
    int fd[2];
    assert(socketpair(AF_UNIX, SOCK_SEQPACKET, 0, fd) == 0);
    g.main_loop = pw_main_loop_new(NULL);
    assert(g.main_loop);
    playback(pw_main_loop_get_loop(g.main_loop));
    uint64_t deadline = now(CLOCK_BOOTTIME) + SECOND / 2;
    assert(send(fd[1], &deadline, sizeof(deadline), 0) == sizeof(deadline));
    heartbeat(&g, fd[0], SPA_IO_IN);
    assert(g.deadline == deadline && supervised(&g));
    /* Replaying a deadline must close playback before the next request. */
    assert(send(fd[1], &deadline, sizeof(deadline), 0) == sizeof(deadline));
    heartbeat(&g, fd[0], SPA_IO_IN);
    assert(g.failed && fcntl(STDOUT_FILENO, F_GETFD) < 0 && errno == EBADF);
    close(fd[0]);
    close(fd[1]);
    pw_main_loop_destroy(g.main_loop);
}

int main(void)
{
    capture();
    pw_init(NULL, NULL);
    supervision();
    pw_deinit();
    return 0;
}
