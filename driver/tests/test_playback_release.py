# SPDX-License-Identifier: GPL-2.0-only
"""A capture stream can outlive playback on the same hardware transport."""
import csrc


def test_playback_release_silences_hardware_slots():
    prefix = r'''
#include <assert.h>
#include <stdbool.h>
#include <string.h>
#define UA_DEV_APOLLO_TWIN_MKII 0x92
#define WRITE_ONCE(x,v) ((x) = (v))
#define cancel_work_sync(w) ((void)(w))
#define UA_SAMPLE_BYTES 4
#define UA_DIR_PLAY 1
#define UA_DIR_REC 0
#define SNDRV_PCM_STREAM_PLAYBACK 0
#define snd_pcm_substream_chip(s) ((s)->ua)
#define atomic_read(p) (*(p))
#define mutex_lock(p) assert(++*(p) == 1)
#define mutex_unlock(p) assert(--*(p) == 0)
#define down_write mutex_lock
#define up_write mutex_unlock
struct ua_audio {
	bool mkii_play_stopped;
	int mkii_silence_work, dma_sem, play_ring, stream_rate[2];
	unsigned int buf_frame_size, play_channels;
	void *play_buf;
};
struct pci_dev { int dev; };
struct ua_device { bool mkii_test; int lock, shutdown, device_type; struct ua_audio audio; struct pci_dev *pdev; };
struct snd_pcm_substream { struct ua_device *ua; int stream; };
static struct ua_device ua;
static unsigned char ring[8192 * 46 * 4 + 1];
static int synced;
static void ua_dma_ring_sync(int *dev, int *r, size_t off, size_t len, bool to_dev)
{
	assert(dev == &ua.pdev->dev && r == &ua.audio.play_ring);
	assert(ua.audio.dma_sem && ua.lock && to_dev);
	assert(off == 0 && len == sizeof(ring) - 1);
	for (size_t i = 0; i < len; ++i) assert(!ring[i]);
	synced++;
}
'''
    main = r'''
int main(void)
{
	struct pci_dev pci = {};
	struct snd_pcm_substream play = {&ua, 0}, rec = {&ua, 1};
	ua.pdev = &pci;
	ua.audio = (struct ua_audio){ .play_buf = ring, .play_channels = 46,
		.buf_frame_size = 8192, .stream_rate = {48000, 48000} };
	memset(ring, 42, sizeof(ring));
	assert(!ua_pcm_hw_free(&rec));
	assert(!synced && ring[0] == 42 && ua.audio.stream_rate[UA_DIR_PLAY] == 48000);
	ua.audio.stream_rate[UA_DIR_REC] = 48000;
	assert(!ua_pcm_hw_free(&play));
	assert(synced == 1 && ring[sizeof(ring)-1] == 42);
	assert(ua.audio.stream_rate[UA_DIR_REC] == 48000 && !ua.audio.stream_rate[UA_DIR_PLAY]);
	ua.shutdown = 1;
	assert(!ua_pcm_hw_free(&play));
	ua.shutdown = 0;
	ua.audio.play_buf = NULL;
	assert(!ua_pcm_hw_free(&play));
	assert(synced == 1 && !ua.audio.dma_sem && !ua.lock);
	return 0;
}
'''
    audio = csrc.source('ua_audio.c')
    body = (csrc.extract(audio, 'static void ua_clear_playback(') +
            csrc.extract(audio, 'static int ua_pcm_hw_free('))
    csrc.build_and_run(prefix + body + main)
