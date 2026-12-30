// SPDX-License-Identifier: GPL-2.0-only
/* Exercise PCM pulls with no process callbacks and no PipeWire server. */
#include "../../audio/desktop.c"
#include <assert.h>

static void wake(void *data, uint64_t count)
{
    (void)data;
    (void)count;
}

static void switch_clock(struct desktop *d, uint32_t flags)
{
    struct spa_io_position position = {.clock.flags = flags};
    io_changed(&d->monitor, SPA_IO_Position, &position, sizeof(position));
    io_changed(&d->line, SPA_IO_Position, &position, sizeof(position));
}

static void check_stall(struct pw_loop *loop, bool line)
{
    struct desktop d = {.loop = loop, .enabled = true};
    d.monitor.owner = d.line.owner = &d;
    d.data_ready = pw_loop_add_event(loop, wake, NULL);
    assert(d.data_ready);
    int32_t playback[DESKTOP_FRAMES][OUTPUTS];
    const unsigned limit = RATE / 2 / DESKTOP_FRAMES;

    /* A clock round trip shorter than one PCM pull still clears both
     * primed flags. Repeat with a long pause, then withhold callbacks. */
    d.monitor.primed = d.line.primed = true;
    switch_clock(&d, SPA_IO_CLOCK_FLAG_FREEWHEEL);
    switch_clock(&d, 0);
    assert(realtime(&d.monitor) && realtime(&d.line));
    assert(!d.monitor.primed && !d.line.primed);

    switch_clock(&d, SPA_IO_CLOCK_FLAG_FREEWHEEL);
    for (unsigned i = 0; i < 2 * limit; i++) {
        assert(!desktop_capture(&d, NULL, 0));
        assert(desktop_playback(&d, playback) == 0);
    }
    switch_clock(&d, 0);
    for (unsigned i = 0; i < limit; i++) {
        assert(!desktop_capture(&d, NULL, 0));
        assert(desktop_playback(&d, playback) == 0);
    }
    if (line)
        assert(desktop_capture(&d, NULL, 0) != NULL);
    else
        assert(desktop_playback(&d, playback) == -EIO);
    assert(d.error && strstr(d.error, line ? "LINE" : "MON"));
    pw_loop_destroy_source(loop, d.data_ready);
}

static void check_close(struct pw_loop *loop, bool resuming)
{
    struct desktop d = {.loop = loop, .enabled = true};
    int pair[2];
    assert(!socketpair(AF_UNIX, SOCK_SEQPACKET, 0, pair));
    d.monitor.owner = d.line.owner = &d;
    d.owner = pw_loop_add_io(loop, pair[0], SPA_IO_IN, false, owner_ready, &d);
    d.data_ready = pw_loop_add_event(loop, wake, NULL);
    assert(d.data_ready && d.owner);
    switch_clock(&d, SPA_IO_CLOCK_FLAG_FREEWHEEL);
    if (resuming)
        switch_clock(&d, 0);
    close(pair[1]);
    owner_ready(&d, pair[0], SPA_IO_HUP);
    clock_removed(&d);
    assert(d.closed && !d.enabled && !d.error);
    int32_t playback[DESKTOP_FRAMES][OUTPUTS];
    memset(playback, 1, sizeof(playback));
    assert(desktop_playback(&d, playback) == 0);
    assert(!memcmp(playback, (int32_t[DESKTOP_FRAMES][OUTPUTS]){{0}}, sizeof(playback)));
    pw_loop_destroy_source(loop, d.data_ready);
}

int main(void)
{
    pw_init(NULL, NULL);
    struct pw_loop *loop = pw_loop_new(NULL);
    assert(loop);
    check_stall(loop, false);
    check_stall(loop, true);
    check_close(loop, false);
    check_close(loop, true);
    pw_loop_destroy(loop);
    pw_deinit();
    puts("PASS desktop freewheel resume timeout on MON and LINE, shutdown in both phases");
}
