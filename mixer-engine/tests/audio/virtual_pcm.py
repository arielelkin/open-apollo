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
                "-Wl,--wrap=snd_pcm_drop", "-x", "c", "-", *flags, "-o", lib],
               check=True, text=True, input="""
#include <alsa/asoundlib.h>
#include <unistd.h>
int __real_snd_pcm_drop(snd_pcm_t *pcm);
int __wrap_snd_pcm_drop(snd_pcm_t *pcm)
{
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
