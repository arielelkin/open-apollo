// SPDX-License-Identifier: GPL-2.0-only
/* One instance sends a frame counter. A silent second instance changes links. */
#include <jack/jack.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static jack_port_t *ports[2];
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

int main(int argc, char **argv)
{
    const char *path = getenv("PIPEWIRE_RUNTIME_DIR");
    const char *stereo[] = {"Apollo Twin MkII MON L/R:playback_FL", "Apollo Twin MkII MON L/R:playback_FR"};
    if (argc != 2 || !getuid() || !path || strncmp(path, "/tmp/oa-stereo-", 15) ||
        !getenv("JACK_NO_START_SERVER") || access("link-test-only", F_OK))
        return 2;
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
