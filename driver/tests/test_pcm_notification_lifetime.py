"""Period notifications never use a substream after pcm_close() and the
transport stops only when both directions are closed.

driver-v2 holds audio->lock for the whole period check (the hrtimer and
the IRQ thread), and pcm_close() clears the substream pointer under the
same lock before ALSA frees the runtime, so a callback either finished
with the substream or never sees it.  Codex's version counted readers and
drained them (ua_audio_notify_get/put/drain, .sync_stop); that machinery
is not needed here.  This checks driver-v2's structure and compiles
ua_pcm_close() as it is.  Rewritten from the parallel Codex work
(test_pcm_notification_lifetime, test_pcm_transaction_serialization).
"""
import csrc

PREFIX = r'''
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#define SNDRV_PCM_STREAM_PLAYBACK 0
#define SNDRV_PCM_STREAM_CAPTURE 1
#define BIT(s) (1u << (s))
#define dev_dbg(...) ((void)0)
#define dev_info_ratelimited(...) ((void)0)
#define ua_mkii_retire_orphan(ua) assert(!ua_locked && !(ua)->mkii_pcm_open)
static int audio_locked, ua_locked, stops, stop_under_lock;
#define spin_lock_irqsave(l, f) do { (f) = 0; assert(!audio_locked); audio_locked = 1; } while (0)
#define spin_unlock_irqrestore(l, f) do { (void)(f); audio_locked = 0; } while (0)
struct snd_pcm_substream;
struct ua_audio { int lock; struct snd_pcm_substream *play_sub, *rec_sub;
		  bool transport_running; unsigned stream_rate[2]; };
struct pci_dev { int dev; };
struct ua_plugin_host { bool mkii_virtual; int mutex; };
struct ua_device { struct ua_audio audio; int lock; struct pci_dev *pdev;
		   struct ua_plugin_host *host;
		   bool mkii_test, mkii_capture_used; unsigned mkii_pcm_open; };
struct snd_pcm_runtime;
struct snd_pcm_substream { struct ua_device *ua; int stream; struct snd_pcm_runtime *runtime; };
#define snd_pcm_substream_chip(s) ((s)->ua)
static void mutex_lock(int *l) { assert(!*l); *l = 1; ua_locked = 1; }
static void mutex_unlock(int *l) { assert(*l); *l = 0; ua_locked = 0; }
static void ua_audio_stop_transport(struct ua_device *ua)
{ stops++; stop_under_lock = ua_locked; ua->audio.transport_running = false; }
'''

MAIN = r'''
int main(void)
{
	struct ua_device ua = { 0 };
	struct snd_pcm_substream play = { &ua, SNDRV_PCM_STREAM_PLAYBACK, NULL };
	struct snd_pcm_substream rec = { &ua, SNDRV_PCM_STREAM_CAPTURE, NULL };

	ua.mkii_test = true;
	ua.mkii_pcm_open = 3;
	ua.audio.play_sub = &play;
	ua.audio.rec_sub = &rec;
	ua.audio.transport_running = true;

	/* One direction closes: its pointer goes, the transport stays */
	assert(ua_pcm_close(&play) == 0);
	assert(!ua.audio.play_sub && ua.audio.rec_sub == &rec);
	assert(!stops && ua.audio.transport_running);

	/* The last one closes: transport stopped, under ua->lock */
	assert(ua.mkii_pcm_open == BIT(SNDRV_PCM_STREAM_CAPTURE));
	assert(ua_pcm_close(&rec) == 0);
	assert(!ua.mkii_pcm_open);
	assert(!ua.audio.rec_sub && stops == 1 && stop_under_lock);
	for (int n = 0; n < 100; n++) {
		ua.mkii_pcm_open = 3;
		ua.audio.play_sub = &play;
		ua.audio.rec_sub = &rec;
		ua.audio.transport_running = true;
		assert(!ua_pcm_close(&rec));
		assert(ua.mkii_pcm_open == BIT(SNDRV_PCM_STREAM_PLAYBACK));
		assert(ua.audio.transport_running && stops == n + 1);
		assert(!ua_pcm_close(&play));
		assert(!ua.mkii_pcm_open && !ua.audio.transport_running);
		assert(stops == n + 2 && stop_under_lock);
	}
	assert(!audio_locked && !ua_locked);
	return 0;
}
'''


def test_close():
    audio = csrc.source('ua_audio.c')
    code = csrc.extract(audio, 'static int ua_pcm_close(')
    csrc.build_and_run(PREFIX + code + MAIN)


def _held_across(body, first, last):
    lock = body.index('spin_lock_irqsave(&audio->lock, flags);')
    unlock = body.index('spin_unlock_irqrestore(&audio->lock, flags);', lock)
    return lock < body.index(first) < body.index(last) < unlock


def test_callbacks_hold_audio_lock_across_the_check():
    audio = csrc.source('ua_audio.c')
    timer = csrc.extract(audio, 'static enum hrtimer_restart '
                                'ua_period_timer_callback(')
    # (the link-down path above takes it for its own XRUN stop first)
    tail = timer[timer.index('rec = audio->rec_sub;') - 200:]
    assert _held_across(tail, 'ua_period_check(audio, play',
                        'ua_period_check(audio, rec')
    thread = csrc.extract(audio, 'void ua_audio_irq_thread(')
    assert _held_across(thread, 'ua_period_check(audio, play',
                        'ua_period_check(audio, rec')
    close = csrc.extract(audio, 'static int ua_pcm_close(')
    assert _held_across(close, 'audio->play_sub = NULL;',
                        'audio->rec_sub = NULL;')
    # The check pins the runtime with the stream lock and skips a
    # substream that is open but not configured
    check = csrc.extract(audio, 'static void ua_period_check(')
    assert 'snd_pcm_stream_lock(sub);' in check
    assert '!rt->period_size || !rt->buffer_size' in check
    # The hard IRQ never wakes a stream itself
    hard = csrc.extract(audio, 'bool ua_audio_irq(')
    assert 'snd_pcm_period_elapsed' not in hard.replace(
        'No snd_pcm_period_elapsed() here', '')


def test_rate_change_reconnects_in_the_same_prepare():
    """The rate-change disconnect is followed by the connect block in the
    same prepare (Codex's test_pcm_rate_reconnect; driver-v2 fixed the
    else-if that skipped it)."""
    audio = csrc.source('ua_audio.c')
    body = csrc.extract(audio, 'ua_pcm_prepare_locked(struct ua_device *ua,')
    rate = body.index('if (sub->runtime->rate != audio->sample_rate) {')
    disc = body.index('ua_audio_disconnect_hw(ua);', rate)
    conn = body.index('if (!audio->connected) {', disc)
    assert 'else if (!audio->connected)' not in body
    assert body.index('ret = ua_audio_connect(ua);', conn) > conn
    assert body.index('ua_dsp_service_start(ua);', conn) > conn


def test_mkii_duplex_reopen():
    audio = csrc.source('ua_audio.c')
    driver = ''.join(csrc.extract(audio, 'static int ua_pcm_' + name + '(') + '\n'
                     for name in ('open', 'hw_params', 'close'))
    csrc.build_and_run(PREFIX + r"""
#include <errno.h>
#define atomic_read(...) 0
#define mutex_trylock(p) (*(p) ? false : (++*(p), true))
#define capable(...) admin
#define SNDRV_PCM_RATE_48000 128
#define SNDRV_PCM_FORMAT_S32_LE 10
#define UA_DIR_PLAY 1
#define UA_DIR_REC 0
#define snd_pcm_hw_constraint_minmax(...) ((void)0)
#define snd_pcm_hw_constraint_msbits(...) 0
#define snd_pcm_hw_rule_add(...) ((void)0)
#define ua_io_map_open_channels(ua,dir,ptr) (*(ptr)=8192, (dir)==UA_DIR_PLAY ? 10U : 16U)
#define ua_mkii_pcm_ready(ua) (ua_locked && ready)
static bool ua_mkii_duplex, mkii_capture_once, ready, admin;
struct hw { unsigned rates, rate_min, rate_max, channels_min, channels_max; };
static struct hw ua_pcm_hw;
struct snd_pcm_runtime { struct hw hw; };
struct snd_pcm_hw_params { unsigned rate, channels, format, frames; };
#define params_rate(hw) ((hw)->rate)
#define params_channels(hw) ((hw)->channels)
#define params_format(hw) ((hw)->format)
#define params_buffer_size(hw) ((hw)->frames)
""" + driver + r"""
int main(void)
{
    struct ua_plugin_host host = {0};
    struct ua_device ua = { .mkii_test = true, .host = &host };
    struct snd_pcm_runtime r[2] = {0};
    struct snd_pcm_substream sub[] = {{&ua, 0, r}, {&ua, 1, r+1}};
    assert(ua_pcm_open(&sub[0]) == -EBUSY);
    assert(ua_pcm_open(&sub[1]) == -EBUSY);
    ua_mkii_duplex = true;
    assert(ua_pcm_open(&sub[1]) == -EBUSY && !ua.mkii_pcm_open);
    ready = true;
    for (int n = 0; n < 100; n++) {
        host.mkii_virtual = n >= 50;
        int first = n % 2, second = 1 - first;
        for (int j = 0; j < 2; j++) {
            int side = j ? second : first;
            struct snd_pcm_hw_params p = {48000, side ? 16 : 10, 10, 8192};
            if (host.mkii_virtual) {
                host.mutex = 1; /* board query or staging has the host */
                assert(ua_pcm_open(&sub[side]) == -EBUSY && host.mutex == 1);
                host.mutex = 0;
            }
            assert(!ua_pcm_open(&sub[side]));
            assert(ua_pcm_open(&sub[side]) == -EBUSY);
            assert(!host.mutex && !ua.lock);
            assert(r[side].hw.rate_min == 48000 && r[side].hw.rate_max == 48000);
            assert(!ua_pcm_hw_params(&sub[side], &p));
            p.rate = 44100;
            assert(ua_pcm_hw_params(&sub[side], &p) == -EINVAL);
            p.rate = 48000;
            p.channels = 2;
            assert(ua_pcm_hw_params(&sub[side], &p) == -EINVAL);
            ua.audio.transport_running = true;
        }
        assert(ua.mkii_pcm_open == 3);
        assert(!ua_pcm_close(&sub[second]));
        assert(ua.audio.transport_running && ua.mkii_pcm_open == BIT(first));
        assert(!ua_pcm_close(&sub[first]));
        assert(!ua.audio.transport_running && !ua.mkii_pcm_open && stops == n + 1);
    }
    ua_mkii_duplex = false;
    mkii_capture_once = admin = true;
    assert(ua_pcm_open(&sub[1]) == -EBUSY);
    return 0;
}
""")
