// SPDX-License-Identifier: GPL-2.0-only
#include "virtual_pcm.h"
#include "pcm.h"
#include <alsa/asoundlib.h>
#include <errno.h>
#include <string.h>
#include <unistd.h>

enum {
    VIRTUAL_ONE = 4,
    WATERMARK = RING - INSERT_MAX_LEAD,
};

static bool hw_device(const char *name)
{
    if (!name || strncmp(name, "hw:", 3))
        return false;
    name += 3;
    size_t n = strspn(name, "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_-");
    return n && !strcmp(name + n, ",0");
}

/* Force an updated hardware pointer even if the last period wake was
 * delayed. Never submit to a ring that is about to run dry. */
static int check_lead(snd_pcm_t *play, unsigned minimum)
{
    snd_pcm_sframes_t avail = snd_pcm_avail(play);
    if (avail < 0)
        return (int)avail;
    return avail > RING - minimum ? -EPIPE : RING - (int)avail;
}

static bool raw_pcm(snd_pcm_t *pcm, int card)
{
    snd_pcm_info_t *info;
    snd_pcm_info_alloca(&info);
    return snd_pcm_type(pcm) == SND_PCM_TYPE_HW && !snd_pcm_info(pcm, info) &&
           snd_pcm_info_get_card(info) == card && snd_pcm_info_get_device(info) == 0;
}

static int run(const char *device, void *ctx, int (*cycle)(void *, const int32_t *, int32_t *),
               int card, oa_desktop_cycle *desktop, unsigned lanes)
{
    const int flags = SND_PCM_NONBLOCK | SND_PCM_NO_AUTO_RESAMPLE | SND_PCM_NO_AUTO_CHANNELS |
                      SND_PCM_NO_AUTO_FORMAT | SND_PCM_NO_SOFTVOL;
    int32_t out[DESKTOP_FRAMES * OUTPUTS] = {0};
    int32_t in[DESKTOP_FRAMES * INPUTS], send[OA_MAX_VIRTUAL_LANES * DESKTOP_FRAMES];
    const char *stage = NULL;
    snd_pcm_t *play, *rec;
    bool play_ready = false, rec_ready = false, cleanup_failed = false;
    if (!geteuid())
        return -EPERM;
    int err = snd_pcm_open(&play, desktop ? "oa_output" : device, SND_PCM_STREAM_PLAYBACK, flags);
    if (err < 0)
        return err;
    err = snd_pcm_open(&rec, desktop ? "oa_input" : device, SND_PCM_STREAM_CAPTURE, flags);
    if (err < 0)
        goto close_play;
    if (desktop && (!raw_pcm(play, card) || !raw_pcm(rec, card))) {
        err = -ENODEV;
        goto done;
    }
    err = oa_pcm_configure(play, false, DESKTOP_FRAMES, WATERMARK);
    if (err < 0)
        goto done;
    play_ready = true;
    for (unsigned i = 0; i < RING; i += DESKTOP_FRAMES) {
        err = oa_pcm_block(play, false, out, DESKTOP_FRAMES, &stage);
        if (err < 0)
            goto done;
    }

    /* ua_pcm_ioctl RESET anchors each direction at PREPARE on the same
     * moving SAMPLE_POS. Delay capture PREPARE itself so frame zero maps
     * to playback frame RING with a 2048..3584 frame lead. Thereafter
     * both indices advance together, even across a batched wakeup. */
    err = oa_pcm_wait(play, WATERMARK);
    if (err < 0)
        goto done;
    err = oa_pcm_configure(rec, true, DESKTOP_FRAMES, DESKTOP_FRAMES);
    if (err < 0)
        goto done;
    rec_ready = true;
    err = check_lead(play, INSERT_MIN_LEAD);
    if (err < 0)
        goto done;
    unsigned lead = (unsigned)err;
    err = snd_pcm_start(rec);
    if (err < 0)
        goto done;
    for (;;) {
        if ((err = oa_pcm_wait(rec, DESKTOP_FRAMES)) < 0 ||
            (err = oa_pcm_block(rec, true, in, DESKTOP_FRAMES, &stage)) < 0 ||
            (err = oa_pcm_wait(play, WATERMARK)) < 0)
            break;
        memset(send, 0, sizeof(send));
        if (desktop) {
            memset(out, 0, sizeof(out));
            struct oa_playback_window window = { .lead = lead, .measured_ns = oa_monotonic_ns() };
            err = check_lead(play, DESKTOP_FRAMES);
            if (err < 0)
                break;
            window.queued = (unsigned)err;
            err = desktop(ctx, in, send, out, &window);
            if (!err && oa_validate_playback(out, DESKTOP_FRAMES, true) < 0)
                err = -ERANGE;
        } else {
            err = cycle(ctx, in, send);
        }
        if (err) {
            if (err > 0)
                err = err == 1 ? 0 : -EPROTO;
            break;
        }
        /* Only the private planar sends may reach the validated Virtual
         * slots, never monitor packet data or a caller-provided index. */
        for (unsigned lane = 0; lane < lanes; lane++)
            for (unsigned i = 0; i < DESKTOP_FRAMES; i++)
                out[i * OUTPUTS + VIRTUAL_ONE + lane] = send[lane * DESKTOP_FRAMES + i];
        if ((err = check_lead(play, DESKTOP_FRAMES)) < 0 ||
            (err = oa_pcm_block(play, false, out, DESKTOP_FRAMES, &stage)) < 0)
            break;
    }
done:
    if (play_ready && snd_pcm_drop(play) < 0)
        cleanup_failed = true;
    if (rec_ready && snd_pcm_drop(rec) < 0)
        cleanup_failed = true;
    if (snd_pcm_close(rec) < 0)
        cleanup_failed = true;
close_play:
    if (snd_pcm_close(play) < 0)
        cleanup_failed = true;
    return cleanup_failed ? -EUCLEAN : err;
}

int oa_virtual_run(const char *device, void *ctx,
                   int (*cycle)(void *ctx, const int32_t *capture, int32_t *send))
{
    if (!hw_device(device) || !cycle)
        return -EINVAL;
    return run(device, ctx, cycle, -1, NULL, 1);
}

int oa_desktop_virtual_run(int card, void *ctx, oa_desktop_cycle *cycle)
{
    return oa_desktop_virtual_lanes(card, ctx, cycle, 1);
}

int oa_desktop_virtual_lanes(int card, void *ctx, oa_desktop_cycle *cycle, unsigned lanes)
{
    if (card < 0 || !cycle || !oa_valid_virtual_lanes(lanes))
        return -EINVAL;
    return run(NULL, ctx, NULL, card, cycle, lanes);
}
