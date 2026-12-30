// SPDX-License-Identifier: GPL-2.0-only
/* Two non-routing streams on the user's graph. The public adapters own the
 * OS volume controls and stay silent if this process goes away. Only the
 * owner can enable the pair, after verifying the four explicit links.
 * The PCM clock keeps moving even without applications on either port.
 */
#include "desktop.h"
#include <pipewire/pipewire.h>
#include <spa/param/audio/format-utils.h>
#include <spa/utils/dll.h>
#include <spa/utils/ringbuffer.h>
#include <spa/param/latency-utils.h>
#include <errno.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

enum {
    CAPACITY = RING,
    STRIDE = 2 * sizeof(int32_t),
    /* MON can wait for data while the ALSA lead plays. LINE has to
     * deliver immediately, even after a capture wake arrives one
     * graph cycle late and the PCM reports periods in pairs. */
    MON_PAD = 2 * DESKTOP_FRAMES,
    LINE_PAD = DESKTOP_QUANTUM + 2 * DESKTOP_FRAMES,
};

/* A client can request smaller blocks while it plays. On exit, the
 * very next request can be a whole quantum. Keep the pre-read LINE
 * queue target stable across that change. */
static int line_reserve(unsigned n)
{
    return LINE_PAD + (n < DESKTOP_QUANTUM ? DESKTOP_QUANTUM - n : 0);
}

/* One writer and one reader per ring. PipeWire runs each stream on a
 * data thread. The main loop services the hardware pipes and owner.
 * Publish whole blocks and never lock or wait in the RT callbacks. */
enum phase { LIVE, FREEWHEEL, REPRIME };
struct fifo {
    struct desktop *owner;
    struct pw_stream *stream;
    struct spa_io_rate_match *rate;
    _Atomic enum phase phase;
    unsigned preroll;
    struct spa_ringbuffer ring;
    struct spa_dll dll;
    int32_t samples[CAPACITY][2];
    atomic_bool primed, running;
};
struct desktop {
    struct pw_loop *loop;
    struct spa_source *owner, *data_ready;
    struct fifo line, monitor;
    struct pw_proxy *clock;
    struct spa_hook clock_listener;
    char group[64];
    _Atomic(const char *) error;
    atomic_bool enabled;
    uint64_t last_capture, missed_at;
    unsigned requested, available;
    char detail[160];
    unsigned discard_mon, playback_lead;
    bool closed;
};

static const char line_underrun[] = "desktop LINE underrun";

/* SPA exposes this area for the node to request adaptive resampling,
 * including on PipeWire versions predating pw_stream_set_rate(). */
static void io_changed(void *data, uint32_t id, void *io, uint32_t size)
{
    struct fifo *f = data;
    if (id == SPA_IO_RateMatch)
        f->rate = size >= sizeof(*f->rate) ? io : NULL;
    if (id == SPA_IO_Position && io && size >= sizeof(struct spa_io_position)) {
        const struct spa_io_position *position = io;
        /* JACK can switch the whole graph to freewheel just to encode a
         * real-time export. Stop the PCM side here on the main loop, as
         * the first process callback can be several seconds away. */
        if (position->clock.flags & SPA_IO_CLOCK_FLAG_FREEWHEEL) {
            f->preroll = 0;
            f->phase = FREEWHEEL;
            struct desktop *d = f->owner;
            /* A MON pull may already be waiting for graph data. */
            if (f == &d->monitor && pw_loop_signal_event(d->loop, d->data_ready) < 0)
                d->error = "cannot signal desktop MON";
        } else if (f->phase == FREEWHEEL)
            f->phase = REPRIME;
    }
}

/* Only the stream thread touches this FIFO while the main loop is
 * servicing PCM with silence. Discard old data before resuming, even
 * for an export shorter than one hardware period. */
static bool realtime(struct fifo *f)
{
    enum phase phase = f->phase;
    if (phase == FREEWHEEL)
        return false;
    if (phase == REPRIME) {
        spa_ringbuffer_init(&f->ring);
        f->primed = false;
        if (f == &f->owner->monitor) {
            memset(f->samples, 0, MON_PAD * STRIDE);
            spa_ringbuffer_write_update(&f->ring, MON_PAD);
            /* A final offline block and the adaptive resampler's tail
             * can arrive after PipeWire has switched the clock back. */
            f->owner->discard_mon = DESKTOP_QUANTUM + MON_PAD;
        }
        spa_dll_init(&f->dll);
        spa_dll_set_bw(&f->dll, SPA_DLL_BW_MIN, DESKTOP_QUANTUM, RATE);
        return atomic_compare_exchange_strong(&f->phase, &phase, LIVE);
    }
    return true;
}

/* The Apollo and desktop graph run from independent oscillators.
 * Control slow drift with the stream's adaptive resampler. Ignore
 * short scheduling excursions in the feedback signal. */
static bool match(struct fifo *f, int error)
{
    double corr = spa_dll_update(&f->dll, SPA_CLAMPD((double)error, -256, 256));
    if (!f->rate)
        return false;
    f->rate->rate = SPA_CLAMPD(1.0 / corr, 0.997, 1.003);
    f->rate->flags |= SPA_IO_RATE_MATCH_FLAG_ACTIVE;
    return true;
}

/* Return the reserve ahead of this block from the same atomic snapshot
 * used for the transfer. The other thread may run at any point. */
static int push(struct fifo *f, const int32_t *frame, unsigned n, unsigned stride)
{
    uint32_t pos;
    unsigned filled = spa_ringbuffer_get_write_index(&f->ring, &pos);
    if (filled > CAPACITY || n > CAPACITY - filled)
        return -ENOSPC;
    for (unsigned i = 0; i < n; i++) {
        int32_t *p = f->samples[(pos + i) % CAPACITY];
        p[0] = frame ? frame[i * stride] : 0;
        p[1] = frame ? frame[i * stride + 1] : 0;
    }
    spa_ringbuffer_write_update(&f->ring, pos + n);
    return (int)filled;
}

static int pop(struct fifo *f, int32_t *frame, unsigned n, unsigned stride)
{
    uint32_t pos;
    unsigned avail = spa_ringbuffer_get_read_index(&f->ring, &pos);
    if (avail > CAPACITY || n > CAPACITY)
        return -EPIPE;
    /* Only LINE waits here for its initial reserve. After startup, never
     * replace a missing block with silence. */
    if (!f->primed) {
        unsigned pad = line_reserve(n);
        unsigned ready = avail > pad ? avail - pad : 0;
        unsigned silence = n > ready ? n - ready : 0;
        memset(frame, 0, silence * stride * sizeof(*frame));
        if (silence == n)
            return 0;
        frame += silence * stride;
        n -= silence;
        f->primed = true;
    }
    if (avail < n) {
        /* MON can wait. For LINE preserve the failed read's own
         * snapshot before publishing the error to the main loop. */
        struct desktop *d = f->owner;
        if (f == &d->line) {
            struct timespec t;
            if (!clock_gettime(CLOCK_BOOTTIME, &t))
                d->missed_at = t.tv_sec * 1000000000ULL + t.tv_nsec;
            d->requested = n;
            d->available = avail;
        }
        return -EAGAIN;
    }
    for (unsigned i = 0; i < n; i++) {
        const int32_t *p = f->samples[(pos + i) % CAPACITY];
        frame[i * stride] = p[0];
        frame[i * stride + 1] = p[1];
    }
    spa_ringbuffer_read_update(&f->ring, pos + n);
    return (int)(avail - n);
}

static struct spa_data *buffer(struct pw_buffer *b)
{
    if (!b->buffer || b->buffer->n_datas != 1)
        return NULL;
    struct spa_data *s = b->buffer->datas;
    return s && s->data && s->chunk && !((uintptr_t)s->data % _Alignof(int32_t)) ? s : NULL;
}

static void on_monitor(void *data)
{
    struct fifo *f = data;
    struct desktop *d = f->owner;
    bool live = realtime(f);
    struct pw_buffer *b;
    while (!d->error && (b = pw_stream_dequeue_buffer(f->stream))) {
        struct spa_data *s = buffer(b);
        if (!s || s->chunk->size > s->maxsize || s->chunk->offset > s->maxsize - s->chunk->size ||
            s->chunk->offset % STRIDE || s->chunk->size % STRIDE || s->chunk->stride != STRIDE ||
            (s->chunk->flags & SPA_CHUNK_FLAG_CORRUPTED)) {
            d->error = "invalid desktop MON buffer";
            return;
        }
        unsigned n = s->chunk->size / STRIDE;
        if (n)
            f->running = true;
        if (live && n && d->enabled) {
            const int32_t *in = SPA_MEMBER(s->data, s->chunk->offset, const int32_t);
            if (d->discard_mon) {
                d->discard_mon -= SPA_MIN(n, d->discard_mon);
                in = NULL;
            }
            int fill = push(f, s->chunk->flags & SPA_CHUNK_FLAG_EMPTY ? NULL : in, n, 2);
            if (fill < 0) {
                d->error = "desktop MON overflow";
                return;
            }
            if (!f->primed)
                f->primed = true;
            if (!match(f, MON_PAD - fill)) {
                d->error = "cannot synchronize desktop MON";
                return;
            }
            if (pw_loop_signal_event(d->loop, d->data_ready) < 0)
                d->error = "cannot signal desktop MON";
        }
        if (pw_stream_queue_buffer(f->stream, b) < 0)
            d->error = "cannot queue desktop MON";
    }
}

static void on_line(void *data)
{
    struct fifo *f = data;
    struct desktop *d = f->owner;
    struct pw_buffer *b = pw_stream_dequeue_buffer(f->stream);
    if (!b || d->error)
        return;
    struct spa_data *s = buffer(b);
    if (!s || !b->requested || b->requested > s->maxsize / STRIDE) {
        d->error = "invalid desktop LINE buffer";
        return;
    }
    f->running = true;
    unsigned n = b->requested;
    if (!realtime(f) || !d->enabled)
        memset(s->data, 0, n * STRIDE);
    else {
        int fill = pop(f, s->data, n, 2);
        if (fill < 0) {
            d->error = fill == -EAGAIN ? line_underrun : "invalid desktop LINE queue";
            return;
        }
        if (f->primed && !match(f, line_reserve(n) - fill)) {
            d->error = "cannot synchronize desktop LINE";
            return;
        }
    }
    s->chunk->flags = 0;
    s->chunk->offset = 0;
    s->chunk->size = n * STRIDE;
    s->chunk->stride = STRIDE;
    b->size = n;
    if (pw_stream_queue_buffer(f->stream, b) < 0)
        d->error = "cannot queue desktop LINE";
}

static void state(void *data, enum pw_stream_state old, enum pw_stream_state current,
                  const char *error)
{
    struct fifo *f = data;
    struct desktop *d = f->owner;
    (void)error;
    if (!d->closed && (current == PW_STREAM_STATE_ERROR ||
                       (old == PW_STREAM_STATE_STREAMING && current != old)))
        d->error = "lost desktop endpoint";
}

static const struct pw_stream_events source_callbacks = {
    PW_VERSION_STREAM_EVENTS, .state_changed = state, .io_changed = io_changed, .process = on_line};
static const struct pw_stream_events sink_callbacks = {
    PW_VERSION_STREAM_EVENTS, .state_changed = state, .io_changed = io_changed, .process = on_monitor};

static struct pw_stream *endpoint(struct desktop *d, struct pw_loop *loop, bool source)
{
    struct fifo *f = source ? &d->line : &d->monitor;
    char name[64], latency[32];
    f->owner = d;
    spa_dll_set_bw(&f->dll, SPA_DLL_BW_MIN, DESKTOP_QUANTUM, RATE);
    snprintf(name, sizeof(name), "oa_%s_%ld", source ? "line" : "monitor", (long)getpid());
    snprintf(latency, sizeof(latency), "%d/%d", DESKTOP_QUANTUM, RATE);
    struct pw_properties *props = pw_properties_new(
        PW_KEY_NODE_NAME, name, PW_KEY_MEDIA_CLASS,
        source ? "Stream/Output/Audio/Internal" : "Stream/Input/Audio/Internal",
        PW_KEY_NODE_GROUP, d->group, PW_KEY_NODE_AUTOCONNECT, "false",
        PW_KEY_NODE_ALWAYS_PROCESS, "true",
        PW_KEY_NODE_LATENCY, latency, PW_KEY_NODE_RATE, "1/48000",
        "state.restore-props", "false", "state.restore-target", "false",
        "node.dont-fallback", "true", "node.dont-reconnect", "true",
        "audio.channels", "2", "audio.position", "[ FL FR ]", NULL);
    if (!props)
        return NULL;
    struct pw_stream *s = pw_stream_new_simple(loop, name, props,
                                              source ? &source_callbacks : &sink_callbacks, f);
    if (!s)
        return NULL;
    enum pw_direction direction = source ? PW_DIRECTION_OUTPUT : PW_DIRECTION_INPUT;
    uint8_t space[1024];
    struct spa_pod_builder b = SPA_POD_BUILDER_INIT(space, sizeof(space));
    const struct spa_pod *params[] = {spa_format_audio_raw_build(
        &b, SPA_PARAM_EnumFormat,
        &SPA_AUDIO_INFO_RAW_INIT(.format = SPA_AUDIO_FORMAT_S32_LE, .channels = 2, .rate = RATE,
                                 .position = {SPA_AUDIO_CHANNEL_FL, SPA_AUDIO_CHANNEL_FR}))};
    if (!params[0] ||
        pw_stream_connect(s, direction, PW_ID_ANY,
                          PW_STREAM_FLAG_MAP_BUFFERS | PW_STREAM_FLAG_DONT_RECONNECT |
                              PW_STREAM_FLAG_RT_PROCESS,
                          params, 1) < 0) {
        pw_stream_destroy(s);
        return NULL;
    }
    return s;
}

/* During negotiation the adapter can replace an initial latency pod.
 * Publish after the stereo links exist, when the owner opens the gate. */
static bool advertise(struct desktop *d, bool source)
{
    uint8_t space[512];
    struct spa_pod_builder b = SPA_POD_BUILDER_INIT(space, sizeof(space));
    /* LINE needs a full request in hand. MON includes the ALSA lead.
     * Both keep a reserve plus, on average, half a PCM period of skew. */
    unsigned frames = DESKTOP_FRAMES / 2 +
                      (source ? LINE_PAD + DESKTOP_QUANTUM : MON_PAD + d->playback_lead);
    uint64_t ns = (frames * 1000000000ULL + RATE - 1) / RATE;
    struct spa_latency_info latency = SPA_LATENCY_INFO(
        source ? SPA_DIRECTION_OUTPUT : SPA_DIRECTION_INPUT,
        .min_ns = ns, .max_ns = ns);
    const struct spa_pod *params[] = {spa_latency_build(&b, SPA_PARAM_Latency, &latency)};
    struct pw_stream *s = source ? d->line.stream : d->monitor.stream;
    return params[0] && pw_stream_update_params(s, params, 1) >= 0;
}

static void owner_ready(void *data, int fd, uint32_t mask)
{
    struct desktop *d = data;
    char op;
    ssize_t n = recv(fd, &op, 1, MSG_TRUNC | MSG_DONTWAIT);
    if (!n || (mask & SPA_IO_HUP)) {
        d->enabled = false;
        d->closed = true;
        pw_loop_destroy_source(d->loop, d->owner);
        /* Service any pending pull with silence. Destroying a graph
         * synchronously here can starve the PCM during orderly shutdown.
         * The supervisor tears the graph down with the PCM workers. */
        pw_loop_signal_event(d->loop, d->data_ready);
        close(fd);
    } else if (n == 1 && op == 'A' && !d->enabled && !(mask & SPA_IO_ERR)) {
        if (d->error)
            return;
        if (!d->line.running || !d->monitor.running) {
            d->error = "desktop streams not running at activation";
            return;
        }
        if (!advertise(d, true) || !advertise(d, false)) {
            d->error = "cannot publish desktop latency";
            return;
        }
        d->enabled = true;
        if (send(fd, "A", 1, MSG_DONTWAIT | MSG_NOSIGNAL) != 1) {
            d->enabled = false;
            d->error = "lost desktop owner";
        }
    } else {
        d->error = "invalid desktop activation";
    }
}

static void clock_removed(void *data)
{
    struct desktop *d = data;
    if (!d->closed)
        d->error = "lost desktop clock";
}

static const struct pw_proxy_events clock_events = {
    PW_VERSION_PROXY_EVENTS, .removed = clock_removed};

struct desktop *desktop_open(struct pw_loop *loop, int owner, struct spa_source *data_ready)
{
    static struct desktop d;
    d.loop = loop;
    d.playback_lead = PLAYBACK_LEAD;
    d.data_ready = data_ready;
    /* The ring starts zeroed. No PCM pull can consume this reserve
     * until the first complete MON block has been published. */
    spa_ringbuffer_write_update(&d.monitor.ring, MON_PAD);
    snprintf(d.group, sizeof(d.group), "oa_clock_%ld", (long)getpid());
    d.line.stream = endpoint(&d, loop, true);
    d.monitor.stream = endpoint(&d, loop, false);
    d.owner = pw_loop_add_io(loop, owner, SPA_IO_IN, false, owner_ready, &d);
    if (!d.line.stream || !d.monitor.stream || !d.owner)
        return NULL;
    /* A timer lets the virtual sink forward MON in the same cycle. The
     * stock Dummy-Driver outranks Freewheel-Driver, so give the pair its
     * own lower-priority timer tied to this connection. No audio links. */
    const struct spa_dict_item props[] = {
        {PW_KEY_FACTORY_NAME, "support.node.driver"}, {PW_KEY_NODE_NAME, d.group},
        {PW_KEY_NODE_GROUP, d.group}, {PW_KEY_PRIORITY_DRIVER, "18000"},
        {PW_KEY_OBJECT_LINGER, "false"}};
    d.clock = pw_core_create_object(pw_stream_get_core(d.line.stream), "spa-node-factory",
                                    PW_TYPE_INTERFACE_Node, PW_VERSION_NODE,
                                    &SPA_DICT_INIT_ARRAY(props), 0);
    if (!d.clock)
        return NULL;
    pw_proxy_add_listener(d.clock, &d.clock_listener, &clock_events, &d);
    return &d;
}

/* Only the main loop formats failures. Leave logging to fail() after
 * the playback socket closes. The last handoff can race the missed
 * read, so report both times on the same clock. */
static const char *status(struct desktop *d)
{
    const char *error = d->error;
    if (error != line_underrun)
        return error;
    snprintf(d->detail, sizeof(d->detail),
             "%s requested=%u available=%u missed_boot_ns=%llu last_capture_boot_ns=%llu",
             error, d->requested, d->available, (unsigned long long)d->missed_at,
             (unsigned long long)d->last_capture);
    return d->detail;
}

bool desktop_insert_lead(struct desktop *d, uint64_t lead)
{
    unsigned remaining = oa_insert_pull_lead(lead);
    if (d->enabled || !remaining)
        return false;
    d->playback_lead = remaining;
    return true;
}

const char *desktop_check(struct desktop *d, bool *ready)
{
    *ready = d->line.running && d->monitor.running && pw_proxy_get_bound_id(d->clock) != PW_ID_ANY;
    return status(d);
}

/* Only freewheel may suspend the graph indefinitely. Count the same
 * half-second startup allowance through a missing callback on resume. */
static bool pcm_ready(struct desktop *d, struct fifo *f)
{
    enum phase phase = f->phase;
    if (!d->enabled || d->error || phase == FREEWHEEL)
        return false;
    if (phase == LIVE && (f == &d->line || f->primed))
        return true;
    if ((f->preroll += DESKTOP_FRAMES) > RATE / 2)
        d->error = f == &d->line ? "desktop LINE did not resume" : "no initial desktop MON samples";
    return false;
}

const char *desktop_capture(struct desktop *d, const int32_t *capture, uint64_t boot_ns)
{
    if (!pcm_ready(d, &d->line))
        return status(d);
    if (push(&d->line, capture, DESKTOP_FRAMES, 2) < 0)
        return "desktop LINE overflow";
    d->last_capture = boot_ns;
    return NULL;
}

int desktop_playback(struct desktop *d, int32_t playback[][OUTPUTS])
{
    if (!pcm_ready(d, &d->monitor)) {
        if (d->error)
            return -EIO;
        memset(playback, 0, DESKTOP_FRAMES * OUTPUTS * sizeof(int32_t));
        return 0;
    }
    return pop(&d->monitor, &playback[0][0], DESKTOP_FRAMES, OUTPUTS);
}
