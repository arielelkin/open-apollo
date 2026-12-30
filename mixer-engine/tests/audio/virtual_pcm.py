# SPDX-License-Identifier: GPL-2.0-only
"""Standalone offline test. The private ALSA hw name resolves only to clock.c."""
from array import array
import ctypes as ct
import errno
import os
from pathlib import Path
import shlex
import subprocess as sp
import tempfile
import time

from run import build_clock, ENGINE, PCM

CONFIG = PCM + """
pcm.hw {
    @args [ CARD DEV ]
    @args.CARD { type string }
    @args.DEV { type integer }
    type asym
    playback.pcm oa_output
    capture.pcm oa_input
}
"""
PTR = ct.POINTER(ct.c_int32)
CYCLE = ct.CFUNCTYPE(ct.c_int, ct.c_void_p, PTR, PTR)


class PlaybackWindow(ct.Structure):
    _fields_ = [("lead", ct.c_uint), ("queued", ct.c_uint), ("measured_ns", ct.c_uint64)]


DESKTOP = ct.CFUNCTYPE(ct.c_int, ct.c_void_p, PTR, PTR, PTR, ct.POINTER(PlaybackWindow))
FRAMES = 256
RING = 8192
BLOCKS = 80


def check(run, folder, fault, expected):
    folder.mkdir()
    os.chdir(folder)
    Path("desktop-pcm").touch()
    Path("batch-capture").touch()
    if fault:
        Path(fault).touch()
    raw = array("i", ((i - 170000) * 256 for i in range((BLOCKS + 2) * FRAMES * 16)))
    Path("line.raw").write_bytes(raw.tobytes())
    calls = 0

    @CYCLE
    def cycle(ctx, capture, send):
        nonlocal calls
        start = calls * FRAMES * 16
        if capture[:FRAMES * 16] != raw[start:start + FRAMES * 16].tolist():
            return -errno.EBADMSG
        if any(send[:FRAMES]):
            return -errno.ENOTEMPTY
        calls += 1
        for i in range(FRAMES):
            send[i] = capture[i * 16 + 7]
        if fault in ("callback", "fault-drop"):
            return -errno.ECANCELED
        return int(calls > BLOCKS)

    for name in (b"default", b"plughw:0,0", b"hw:,0", b"hw:0,1"):
        assert run(name, None, cycle) == -errno.EINVAL
    assert not Path("pcm.calls").exists()
    status = run(b"hw:Mock,0", None, cycle)
    log = Path("pcm.calls").read_text().splitlines()
    assert status == expected, (fault, status, log)
    for stream in "PC":
        assert log.count(stream + " close") == 1
        assert log.count(stream + " prepare") <= 1
    if expected:
        assert calls == int(fault in ("callback", "fault-drop"))
        print("PASS", fault, status)
        return
    assert calls == BLOCKS + 1
    origins = {line[0]: int(line.split()[2]) for line in log if " origin " in line}
    lag = RING + origins["P"] - origins["C"]
    assert 2048 <= lag <= 3584, lag
    playback = array("i", Path("monitor.raw").read_bytes())
    wanted = array("i", [0]) * ((RING + BLOCKS * FRAMES) * 10)
    wanted[RING * 10 + 4::10] = raw[7:BLOCKS * FRAMES * 16:16]
    assert playback == wanted, len(playback)
    print("PASS", fault or "normal", "lag", lag)


def desktop(run, folder, spill, count=1, late=False):
    folder.mkdir()
    os.chdir(folder)
    Path("desktop-pcm").touch()
    Path("batch-capture").touch()
    Path("line.raw").write_bytes(bytes((BLOCKS + 2) * FRAMES * 16 * 4))
    leads = []
    monitor = array("i", [-(2**31), 2**31 - 1] + [0] * 8) * FRAMES
    signals = [array("i", ((-1)**lane * (lane * FRAMES + i) for i in range(FRAMES)))
               for lane in range(count)]

    @DESKTOP
    def cycle(ctx, capture, send, packet, timing):
        w = timing.contents
        if not (FRAMES <= w.queued <= 3584 and 0 < w.measured_ns <= time.monotonic_ns()):
            return -errno.ERANGE
        if any(packet[:10 * FRAMES]) or any(send[:FRAMES * count]):
            return -errno.ENOTEMPTY
        leads.append(w.lead)
        ct.memmove(packet, monitor.buffer_info()[0], len(monitor) * 4)
        for lane, samples in enumerate(signals):
            for i, sample in enumerate(samples):
                send[lane * FRAMES + i] = sample
        if late:
            Path("late-dsp").touch()
        if spill:
            packet[10 * (FRAMES - 1) + 3 + count] = 1  # Reject even if overwritten later.
        return int(len(leads) > BLOCKS)

    assert run(8, None, cycle) == -errno.ENODEV and not leads
    assert "prepare" not in Path("pcm.calls").read_text()
    assert run(7, None, cycle) == (-errno.ERANGE if spill else -errno.EPIPE if late else 0)
    # The fixture also calls stop during close. Check explicit DROPs only.
    assert Path("drops").read_text() == "PC"
    assert len(leads) == (1 if spill or late else BLOCKS + 1)
    assert len(set(leads)) == 1 and 2048 <= leads[0] <= 3584
    playback = array("i", Path("monitor.raw").read_bytes())
    wanted = array("i", [0]) * (RING * 10)
    if not spill and not late:
        for lane, samples in enumerate(signals):
            monitor[4 + lane::10] = samples
        wanted.extend(monitor * BLOCKS)
    assert playback == wanted
    channels = f"MON + {count} Virtual"
    print("PASS desktop", "reject spill" if spill else "late DSP" if late else channels, "lead", leads[0])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        build_clock(root)
        config = root / "alsa.conf"
        config.write_text(CONFIG)
        os.environ.update(ALSA_CONFIG_PATH=str(config), ALSA_PLUGIN_DIR=str(root))
        flags = shlex.split(sp.check_output(["pkg-config", "--cflags", "--libs", "alsa"], text=True))
        lib = root / "test.so"
        sp.run(["cc", "-Wall", "-Wextra", "-Werror", "-fPIC", "-shared",
                ENGINE / "audio/pcm.c", ENGINE / "audio/virtual_pcm.c",
                "-Wl,--wrap=snd_pcm_drop,--wrap=snd_pcm_type,--wrap=snd_pcm_info,--wrap=snd_pcm_avail",
                "-Wl,--wrap=snd_pcm_info_get_card,--wrap=snd_pcm_info_get_device",
                "-x", "c", "-", *flags, "-o", lib],
               check=True, text=True, input="""
#include <alsa/asoundlib.h>
#include <unistd.h>
/* Only this fixture library reports the synthetic PCMs as hw:7,0. */
snd_pcm_type_t __wrap_snd_pcm_type(snd_pcm_t *pcm) { (void)pcm; return SND_PCM_TYPE_HW; }
int __wrap_snd_pcm_info(snd_pcm_t *pcm, snd_pcm_info_t *info) { (void)pcm; (void)info; return 0; }
int __wrap_snd_pcm_info_get_card(const snd_pcm_info_t *info) { (void)info; return 7; }
unsigned __wrap_snd_pcm_info_get_device(const snd_pcm_info_t *info) { (void)info; return 0; }
/* A late DSP finishes after the queue falls below one period. */
snd_pcm_sframes_t __real_snd_pcm_avail(snd_pcm_t *pcm);
snd_pcm_sframes_t __wrap_snd_pcm_avail(snd_pcm_t *pcm)
{
    if (snd_pcm_stream(pcm) == SND_PCM_STREAM_PLAYBACK && !unlink("late-dsp"))
        return 8192 - 255;
    return __real_snd_pcm_avail(pcm);
}
int __real_snd_pcm_drop(snd_pcm_t *pcm);
int __wrap_snd_pcm_drop(snd_pcm_t *pcm)
{
    FILE *calls = fopen("drops", "a");
    if (!calls)
        return -EIO;
    fputc(snd_pcm_stream(pcm) == SND_PCM_STREAM_PLAYBACK ? 'P' : 'C', calls);
    fclose(calls);
    int err = __real_snd_pcm_drop(pcm);
    return unlink("fault-drop") == 0 ? -EIO : err;
}
""")
        run = ct.CDLL(str(lib)).oa_virtual_run
        run.argtypes = [ct.c_char_p, ct.c_void_p, CYCLE]
        for fault, expected in (("", 0), ("late-playback", 0), ("callback", -errno.ECANCELED),
                                ("fault-suspend-c", -errno.ESTRPIPE), ("fault-xrun", -errno.EPIPE),
                                ("fault-drop", -errno.EUCLEAN)):
            check(run, root / (fault or "normal"), fault, expected)
        combined = ct.CDLL(str(lib)).oa_desktop_virtual_run
        combined.argtypes = [ct.c_int, ct.c_void_p, DESKTOP]
        desktop(combined, root / "combined", False)
        desktop(combined, root / "spill", True)
        desktop(combined, root / "late", False, late=True)

        lanes = ct.CDLL(str(lib)).oa_desktop_virtual_lanes
        lanes.argtypes = [ct.c_int, ct.c_void_p, DESKTOP, ct.c_uint]
        for n in (0, 3, 5):
            assert lanes(7, None, DESKTOP(lambda *args: 1), n) == -errno.EINVAL
        for n in (2, 4):
            for spill in (False, True):
                desktop(lambda *args: lanes(*args, n), root / f"{n}-{spill}", spill, count=n)
