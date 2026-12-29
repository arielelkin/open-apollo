// SPDX-License-Identifier: GPL-2.0-only
/* One unprivileged ALSA process per direction. The only PCM names used here
 * are in the daemon's private ALSA configuration. Never resume or reprepare
 * after a transfer error, including ESTRPIPE. */
#include "pcm.h"
#include <alsa/asoundlib.h>
#include <errno.h>
#include <inttypes.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

int oa_pcm_configure(snd_pcm_t *pcm, bool capture, unsigned period, unsigned avail)
{
    snd_pcm_hw_params_t *hw;
    snd_pcm_sw_params_t *sw;
    const unsigned channels = capture ? INPUTS : OUTPUTS;
    int err;
    snd_pcm_hw_params_alloca(&hw);
    snd_pcm_sw_params_alloca(&sw);
    /* hw_params prepares the stream once. Pin every negotiated dimension
     * instead of rounding to the nearest values offered by a PCM. */
    if ((err = snd_pcm_hw_params_any(pcm, hw)) < 0 ||
        (err = snd_pcm_hw_params_set_access(pcm, hw, SND_PCM_ACCESS_RW_INTERLEAVED)) < 0 ||
        (err = snd_pcm_hw_params_set_format(pcm, hw, SND_PCM_FORMAT_S32_LE)) < 0 ||
        (err = snd_pcm_hw_params_set_channels(pcm, hw, channels)) < 0 ||
        (err = snd_pcm_hw_params_set_rate(pcm, hw, RATE, 0)) < 0 ||
        (err = snd_pcm_hw_params_set_period_size(pcm, hw, period, 0)) < 0 ||
        (err = snd_pcm_hw_params_set_buffer_size(pcm, hw, RING)) < 0 ||
        (err = snd_pcm_hw_params(pcm, hw)) < 0 || (err = snd_pcm_sw_params_current(pcm, sw)) < 0 ||
        (err = snd_pcm_sw_params_set_avail_min(pcm, sw, avail)) < 0 ||
        (err = snd_pcm_sw_params_set_start_threshold(pcm, sw, capture ? 1 : RING)) < 0 ||
        (err = snd_pcm_sw_params_set_stop_threshold(pcm, sw, RING)) < 0 ||
        (err = snd_pcm_sw_params(pcm, sw)) < 0)
        return err;
    return 0;
}

/* One complete period, zero for stdin EOF, or a negative error. */
static int pipe_block(bool capture, int32_t *data, size_t size)
{
    char *ptr = (char *)data;
    while (size) {
        ssize_t n = capture ? write(STDOUT_FILENO, ptr, size) : read(STDIN_FILENO, ptr, size);
        if (n < 0 && errno == EINTR)
            continue;
        if (n < 0)
            return -errno;
        if (!n) {
            if (capture)
                return -EIO;
            return ptr == (char *)data ? 0 : -EPROTO;
        }
        ptr += n;
        size -= (size_t)n;
    }
    return 1;
}

int oa_validate_playback(const int32_t *data, unsigned period, bool unity)
{
    /* Recheck the whole period at the final handoff, before sending
     * even one frame. All other output lanes must stay silent. */
    const int32_t cap = (INT64_C(1) << 31) / TEST_DIVISOR;
    for (size_t i = 0; i < period * OUTPUTS; i++) {
        /* Unity accepts the entire signed 32-bit range on MON L/R. */
        if (i % OUTPUTS < 2 ? !unity && (data[i] > cap || data[i] < -cap) : data[i] != 0)
            return -ERANGE;
    }
    return 1;
}

static uint64_t monotonic_ns(void)
{
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t))
        return 0;
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

/* Nonblocking readi() can return every few samples even with avail_min
 * set. Return the observed availability at the watermark. */
int oa_pcm_wait(snd_pcm_t *pcm, unsigned watermark)
{
    for (;;) {
        snd_pcm_sframes_t avail = snd_pcm_avail_update(pcm);
        if (avail < 0)
            return (int)avail;
        if (avail >= RING)
            return -EPIPE;
        if (avail >= watermark)
            return (int)avail;
        int ready = snd_pcm_wait(pcm, 500);
        if (ready <= 0)
            return ready ? ready : -ETIMEDOUT;
    }
}

/* Preserve the entire silent START ring. Let that silence drain once,
 * then pull one period at a time at playback's own watermark. */
static int desktop_block(uint64_t completed, int32_t *data)
{
    const size_t size = DESKTOP_FRAMES * OUTPUTS * sizeof(*data);
    if (send(STDIN_FILENO, &completed, sizeof(completed), MSG_NOSIGNAL) != sizeof(completed))
        return -EPIPE;
    ssize_t n = recv(STDIN_FILENO, data, size, MSG_TRUNC);
    if (n < 0)
        return -errno;
    return n == (ssize_t)size ? 1 : !n ? 0 : -EPROTO;
}

int oa_pcm_block(snd_pcm_t *pcm, bool capture, int32_t *data, unsigned count,
                 const char **stage)
{
    while (count) {
        snd_pcm_sframes_t n =
            capture ? snd_pcm_readi(pcm, data, count) : snd_pcm_writei(pcm, data, count);
        if (n == -EAGAIN) {
            int ready = snd_pcm_wait(pcm, 500);
            if (ready <= 0) {
                *stage = "alsa-wait";
                return ready ? ready : -ETIMEDOUT;
            }
            continue;
        }
        if (n < 0)
            return (int)n;
        if (!n || (snd_pcm_uframes_t)n > count)
            return -EIO;
        data += n * (capture ? INPUTS : OUTPUTS);
        count -= (unsigned)n;
    }
    return 0;
}

int run_pcm(bool capture, bool unity, bool desktop)
{
    const char *name = capture ? "oa_input" : "oa_output";
    const char *stage = "alsa-open";
    const char *reason = NULL;
    uint64_t completed = 0;
    /* Keep just the current pull, in memory. An underrun reported by writei
     * may have happened while waiting for the graph to supply this block. */
    uint64_t previous_write = 0, request = 0, reply = 0, submit = 0;
    int writable = 0;
    const unsigned period = desktop ? DESKTOP_FRAMES : FRAMES;
    const unsigned avail = desktop && !capture ? RING - PLAYBACK_LEAD : period;
    static int32_t block[FRAMES * INPUTS];
    snd_pcm_t *pcm = NULL;
    /* A lost reader must reach the stdout error path. */
    if (capture)
        signal(SIGPIPE, SIG_IGN);
    int err = snd_pcm_open(&pcm, name, capture ? SND_PCM_STREAM_CAPTURE : SND_PCM_STREAM_PLAYBACK,
                           SND_PCM_NONBLOCK | SND_PCM_NO_AUTO_RESAMPLE | SND_PCM_NO_AUTO_CHANNELS |
                               SND_PCM_NO_AUTO_FORMAT | SND_PCM_NO_SOFTVOL);
    bool opened = err >= 0;
    if (opened) {
        stage = "alsa-configure";
        err = oa_pcm_configure(pcm, capture, period, avail);
        if (err >= 0 && desktop && !capture) {
            stage = "silent-prefill";
            for (unsigned i = 0; err >= 0 && i < RING; i += period)
                err = oa_pcm_block(pcm, false, block, period, &stage);
            if (err >= 0)
                previous_write = monotonic_ns();
        }
        while (err >= 0) {
            /* The first capture read starts the PCM. */
            if (desktop && (!capture || completed)) {
                stage = "alsa-watermark";
                err = oa_pcm_wait(pcm, avail);
                if (!capture) {
                    writable = err;
                    request = reply = submit = 0;
                }
                if (err < 0) {
                    if (err == -EPIPE)
                        reason = "XRUN";
                    break;
                }
            }
            if (!capture) {
                stage = desktop ? "playback-handoff" : "stdin";
                if (desktop) {
                    request = monotonic_ns();
                    err = desktop_block(completed, block);
                    reply = monotonic_ns();
                } else {
                    err = pipe_block(false, block, period * OUTPUTS * sizeof(*block));
                }
                if (err > 0) {
                    stage = "validate";
                    err = oa_validate_playback(block, period, unity);
                }
                if (err <= 0) {
                    if (!err)
                        reason = "EOF";
                    break;
                }
            }
            stage = capture ? "alsa-read" : "alsa-write";
            if (desktop && !capture)
                submit = monotonic_ns();
            err = oa_pcm_block(pcm, capture, block, period, &stage);
            if (err < 0) {
                if (err == -EPIPE)
                    reason = "XRUN";
                break;
            }
            if (desktop && !capture)
                previous_write = monotonic_ns();
            if (capture) {
                /* Read the complete hardware frame, but only pass LINE
                 * 1/2 to the desktop, in one small pipe transfer. */
                if (desktop)
                    for (unsigned i = 0; i < period; i++) {
                        block[2 * i] = block[INPUTS * i];
                        block[2 * i + 1] = block[INPUTS * i + 1];
                    }
                err = pipe_block(true, block, period * (desktop ? 2 : INPUTS) * sizeof(*block));
                if (err <= 0) {
                    stage = "stdout";
                    break;
                }
            }
            completed++;
        }
    }
    /* Record when we first observed the failure. EOF can follow an earlier
     * underrun while blocked on stdin. Sample state before drop changes it. */
    uint64_t mono_ns = monotonic_ns();
    const char *state = opened ? snd_pcm_state_name(snd_pcm_state(pcm)) : "unopened";
    if (opened) {
        snd_pcm_drop(pcm);
        snd_pcm_close(pcm);
    }
    if (previous_write)
        fprintf(stderr, "%s pull prev_write_ns=%" PRIu64 " writable=%d request_ns=%" PRIu64
                        " reply_ns=%" PRIu64 " submit_ns=%" PRIu64 "\n",
                name, previous_write, writable, request, reply, submit);
    fprintf(stderr, "%s stopped (%s) stage=%s err=%d pcm_state=%s completed_periods=%" PRIu64
                    " mono_ns=%" PRIu64 "\n",
            name, reason ? reason : snd_strerror(err), stage, err, state ? state : "unknown",
            completed, mono_ns);
    return EXIT_FAILURE;
}
