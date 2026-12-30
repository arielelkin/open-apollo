// SPDX-License-Identifier: GPL-2.0-only
/* One instance sends a frame counter. A silent second instance changes links. */
#include <jack/jack.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static jack_port_t *ports[2];
static jack_port_t *capture[2];
static int reference;
static _Atomic int interrupt_cycle;

static int process(jack_nframes_t n, void *arg)
{
    (void)arg;
    static unsigned frame;
    float *l = jack_port_get_buffer(ports[0], n);
    float *r = jack_port_get_buffer(ports[1], n);
    for (jack_nframes_t i = 0; i < n; i++) {
        float y = reference ? (float)(1 + (frame++ % (1u << 22))) / 8388608.0f : 0;
        l[i] = y;
        r[i] = -y;
    }
    if (atomic_load(&interrupt_cycle)) {
        /* Intentionally lose just this test client before it returns the
         * cycle. The parent terminates this private process on handshake. */
        if (write(STDOUT_FILENO, "b", 1) != 1) _exit(10);
        for (;;) pause();
    }
    return 0;
}

/* Only the echo client uses these. Keep diagnostics off its process
 * thread. A skipped cycle need not produce a JACK xrun notification. */
static _Atomic unsigned xruns;
static unsigned discontinuities;
static jack_nframes_t smallest = UINT32_MAX, largest;
static uint64_t worst_ns;
static atomic_int freewheel, probe, unexpected_input;
static atomic_uint probe_frames;

static void switched(int active, void *arg)
{
    (void)arg;
    atomic_store(&freewheel, active);
}

static int xrun(void *arg)
{
    (void)arg;
    atomic_fetch_add(&xruns, 1);
    return 0;
}

static int echo(jack_nframes_t n, void *arg)
{
    static uint64_t last;
    static jack_nframes_t next;
    const jack_default_audio_sample_t *left = jack_port_get_buffer(capture[0], n);
    const jack_default_audio_sample_t *right = jack_port_get_buffer(capture[1], n);
    if (atomic_load(&freewheel)) {
        /* Drive opposite polarity through the last freewheel cycle,
         * so a stale callback reaching MON is unambiguous. */
        float value = atomic_load(&probe) ? -1.0f / 128 : 0;
        float *l = jack_port_get_buffer(ports[0], n);
        float *r = jack_port_get_buffer(ports[1], n);
        for (jack_nframes_t i = 0; i < n; i++) {
            if (value && (left[i] != 0 || right[i] != 0))
                atomic_store(&unexpected_input, 1);
            l[i] = value;
            r[i] = -value;
        }
        atomic_fetch_add(&probe_frames, n);
        last = 0;
        return 0;
    }
    /* The fixture keeps both channels active between markers. Ignore
     * the silent graph negotiation before the first marker. */
    if (left[0] != 0) {
        if (n < smallest) smallest = n;
        if (n > largest) largest = n;
        struct timespec ts;
        clock_gettime(CLOCK_MONOTONIC, &ts);
        uint64_t now = ts.tv_sec * 1000000000ULL + ts.tv_nsec;
        jack_nframes_t frame = jack_last_frame_time(arg);
        if (last) {
            if (next != frame) discontinuities++;
            if (now - last > worst_ns) worst_ns = now - last;
        }
        last = now;
        next = frame + n;
    } else {
        last = 0;
    }
    memcpy(jack_port_get_buffer(ports[0], n), left, n * sizeof(*left));
    memcpy(jack_port_get_buffer(ports[1], n), right, n * sizeof(*right));
    return 0;
}

/* The offline desktop supplies LINE from a file and sends MON to a file.
 * Ask the same JACK server as Ardour for the latency on all four ports. */
static int roundtrip(const char *playback[])
{
    const char *input[] = {"Apollo Twin MkII LINE 1/2:capture_FL", "Apollo Twin MkII LINE 1/2:capture_FR"};
    jack_client_t *c = jack_client_open("qa_echo", JackNoStartServer | JackUseExactName, NULL);
    if (!c || jack_get_sample_rate(c) != 48000) return 3;
    for (int i = 0; i < 2; i++) {
        capture[i] = jack_port_register(c, i ? "R in" : "L in", JACK_DEFAULT_AUDIO_TYPE, JackPortIsInput, 0);
        ports[i] = jack_port_register(c, i ? "R out" : "L out", JACK_DEFAULT_AUDIO_TYPE, JackPortIsOutput, 0);
        if (!capture[i] || !ports[i]) return 4;
    }
    if (jack_set_xrun_callback(c, xrun, NULL) || jack_set_freewheel_callback(c, switched, NULL) ||
        jack_set_process_callback(c, echo, c) || jack_activate(c)) return 5;
    for (int i = 0; i < 2; i++)
        if (jack_connect(c, input[i], jack_port_name(capture[i])) ||
            jack_connect(c, jack_port_name(ports[i]), playback[i])) return 6;
    puts("ready");
    fflush(stdout);
    int op;
    while ((op = getchar()) == 'f') {
        atomic_store(&probe_frames, 0);
        if (jack_set_freewheel(c, 1)) return 11;
        while (atomic_load(&probe_frames) < 8192) usleep(1000);
        atomic_store(&probe, 1);
        unsigned begin = atomic_load(&probe_frames);
        while (atomic_load(&probe_frames) - begin < 48000) usleep(1000);
        puts("freewheel");
        fflush(stdout);
        if (getchar() != 'r') return 12;
        if (jack_set_freewheel(c, 0)) return 13;
        while (atomic_load(&freewheel)) usleep(1000);
        atomic_store(&probe, 0);
        if (atomic_load(&unexpected_input)) return 14;
        puts("realtime");
        fflush(stdout);
    }
    if (op != 'q') return 7;
    printf("%u", jack_get_buffer_size(c));
    for (int i = 0; i < 2; i++) {
        jack_latency_range_t in, out;
        jack_port_t *src = jack_port_by_name(c, input[i]);
        jack_port_t *dst = jack_port_by_name(c, playback[i]);
        if (!src || !dst) return 8;
        jack_port_get_latency_range(src, JackCaptureLatency, &in);
        jack_port_get_latency_range(dst, JackPlaybackLatency, &out);
        printf(" %u %u %u %u", in.min, in.max, out.min, out.max);
    }
    if (jack_client_close(c)) return 9;
    printf(" %u %u\n", smallest, largest);
    fprintf(stderr, "JACK callbacks: %u frame discontinuities, longest interval %.2f ms, "
            "%u xrun notices including graph setup\n", discontinuities, worst_ns / 1e6,
            atomic_load(&xruns));
    return discontinuities ? 10 : 0;
}

int main(int argc, char **argv)
{
    const char *path = getenv("PIPEWIRE_RUNTIME_DIR");
    const char *stereo[] = {"Apollo Twin MkII MON L/R:playback_FL", "Apollo Twin MkII MON L/R:playback_FR"};
    if (argc != 2 || !getuid() || !path || strncmp(path, "/tmp/oa-stereo-", 15) ||
        !getenv("JACK_NO_START_SERVER") || access("link-test-only", F_OK))
        return 2;
    if (!strcmp(argv[1], "roundtrip")) return roundtrip(stereo);
    if (!strcmp(argv[1], "physical")) {
        /* Ardour auto-connects Master to physical JACK outputs. */
        jack_client_t *sink = jack_client_open("qa_sink", JackNoStartServer | JackUseExactName, NULL);
        if (!sink) return 3;
        for (int i = 0; i < 2; i++)
            if (!jack_port_register(sink, i ? "R" : "L", JACK_DEFAULT_AUDIO_TYPE,
                                    JackPortIsInput | JackPortIsPhysical | JackPortIsTerminal, 0))
                return 4;
        if (jack_activate(sink)) return 5;
        puts("ready");
        fflush(stdout);
        getchar();
        return jack_client_close(sink);
    }
    reference = !strcmp(argv[1], "reference");
    if (!reference && strcmp(argv[1], "silent")) return 2;
    jack_client_t *c = NULL;
    int op;
    while ((op = getchar()) != EOF) {
        if (op == 'c') {
            if (!c) {
                c = jack_client_open(reference ? "qa_reference" : "qa_silence",
                                     JackNoStartServer | JackUseExactName, NULL);
                if (!c || jack_get_sample_rate(c) != 48000 || jack_get_buffer_size(c) != 2048)
                    return 3;
                for (int i = 0; i < 2; i++) {
                    ports[i] = jack_port_register(c, i ? "R" : "L", JACK_DEFAULT_AUDIO_TYPE,
                                                  JackPortIsOutput, 0);
                    if (!ports[i]) return 4;
                }
                if (jack_set_process_callback(c, process, NULL) || jack_activate(c)) return 5;
            }
            for (int i = 0; i < 2; i++)
                if (jack_connect(c, jack_port_name(ports[i]), stereo[i])) return 6;
        } else if (op == 'd' && c) {
            for (int i = 0; i < 2; i++)
                if (jack_disconnect(c, jack_port_name(ports[i]), stereo[i])) return 7;
        } else if (op == 'b' && c && !reference) {
            atomic_store(&interrupt_cycle, 1);
            continue;
        } else if (op == 'e' && c) {
            if (jack_client_close(c)) return 8;
            c = NULL;
        } else {
            return 9;
        }
        putchar(op);
        fflush(stdout);
    }
    return c ? jack_client_close(c) : 0;
}
