# SPDX-License-Identifier: GPL-2.0-only
"""Synthetic data only. No devices, external programs or system services."""

from contextlib import ExitStack
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

from twin_service import profile, trusted, validation, worker


def slot(bus):
    return f"{0xabcd:04x}:{bus:02x}:03.1"


def endpoint(path, model="1A00:0002", subsystem="1A00:000D"):
    path.mkdir()
    (path / "uevent").write_text(
        f"PCI_ID={model}\nPCI_SUBSYS_ID={subsystem}\nPCI_SLOT_NAME={path.name}\n"
    )
    return path


def config(command, status=0):
    data = bytearray(64)
    struct.pack_into("<HHHH", data, 0, 0x1A00, 2, command, status)
    struct.pack_into("<HH", data, 44, 0x1A00, 13)
    return data


def dsp_snapshot(phase, *, mixed_sent=None, queries=0, admitted=0):
    """Synthetic strip gates. Supply independent DSP 1 counters for a mixed session."""
    clock = """clock source 0x0c
firmware rate info 0x00000201 (rate index 2)
rate 48000 Hz (index 2)
clock locked yes (0 changes)
rate acks to the DSPs (rate_ack_real=1): 1, last 48000 Hz"""
    dsp = [
        "dsps 2 (connected yes, firmware not loaded)",
        "error counters xrun stops 0 (+0 for layout changes), pcie errors 0, AX faults 0, "
        "DSP error vectors 0, block-send errors 0 (last kext result 0)",
    ]
    live = phase == "live"
    epoch = 3 if phase == "stopped" else 2
    virtual = int(mixed_sent is not None)
    host = [f"plug-in host plugin_host={virtual}, active, epoch {epoch}"]
    geometry = ("size 00004000 0000a9b9 00001fff 00ff51b0 base 000e0000 00092800 000c5000 "
                "08008e50 scratch 00000080 00000080 00008000")
    offsets = (*range(0x10, 0x20, 4), *range(0x184, 0x1a0, 4))
    for i, boot in enumerate(("00001c03", "00000003")):
        dsp.append(f"dsp {i}: window BAR0, rings allocated")
        status = "10000000" if i else "00000400"
        dsp.append(f"  +0x000 status 0x{status}")
        values = [word for word in geometry.split() if len(word) == 8]
        dsp.extend(f"  +0x{off:03x} pool 0x{word}" for off, word in zip(offsets, values))
        dsp.append("  +0x1a4 boot word 0x" + ("0008000b" if i else "00081c0b"))
        for ring in ("cmd ", "resp"):
            dsp.append(f"  {ring} ring: sw write 1, last pos 1; hw WRITE_PTR 1 DOORBELL 1 POSITION 1")
        host.extend([f"DSP {i}: owned, boot word 0x{boot}: cold", "  registers: " + geometry])
        pools = [(0, 0)] * 4
        if live and i:
            pools = ([(994, 5), (206, 10), (32, 2), (17440, 14)] if virtual else
                     [(994, 5), (168, 8), (32, 2), (16416, 10)])
        for n, (words, count) in enumerate(pools):
            host.append(f"  pool {n}: base 0 used {words} free 1 allocations {count} holds {count}")
        sent = {
            "idle": (0, 0, 0, 0, 0, 0, 0),
            "live": (7, 5, 20, 2, 4, 0, 0),
            "stopped": (8, 5, 20, 2, 4, 2, 5),
        }[phase if i else "idle"]
        if virtual:
            sent = mixed_sent if i else (queries, 0, 0, 0, 0, 0, 0)
        tx, uploads, fills, specs, writes, stops, releases = sent
        host.append(f"  sent: transactions {tx}, uploads {uploads} (replies ok {uploads}, bad 0), "
                    f"zero-fills {fills}, memspecs {specs}, writes {writes}, stops {stops}, "
                    f"releases {releases}, timeouts 0")
    state = "live" if live else "idle"
    started = int(phase != "idle")
    dsp.extend([
        f"input strips on (input_strips=1, mask 0x3, virtual 0x{virtual}, form sdk), state {state}",
        "  DSP 1: owned by this driver, boot word 0x00000003 at the last cold start",
        f"  passes {started}, completed {started}, teardowns {int(phase == 'stopped')}, "
        f"failures 0, rate {48000 * started} Hz",
    ])
    if live:
        for i, address in enumerate(("9d1b0", "9d15c")):
            dsp.append(f"  strip {i}: input {i+1} (DSP input {i}), instance 0x{address}, live (taken)")
        if virtual:
            dsp.append("  strip 2: Virtual 1 (DSP input 24), instance 0x9d108, live (taken)")
    host.extend(["transactions: 0 held (0 bytes), 0 awaiting replies, 0 leaked",
                 "catalog: 5 module(s)", "instances: 0"])
    for key, address in zip(profile.PINS, ("e0000", "e006c", "e025c", "e038c", "e03a2")):
        entry = (f"  module 0x{key} arch 2 kind 0, 1 words, 4 bytes, "
                 f"sha256 {profile.PINS[key][:16]}.., users 1, resident:")
        if live:
            dsp.append(f"  module 0x{key}: resident at 0x{address}")
            entry += f" DSP 1 @0x{address}"
        host.append(entry)
    if virtual:
        dsp.append(f"bus_coef_cache {6 * started} of 448 cells, 0 replay(s)")
        host.append(f"authorization: {queries} board queries (0 failed), {admitted} admitted, 0 refused")
    return clock, "\n".join(dsp), "\n".join(host)


class Offline(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.use = stack.enter_context
        self.base = Path(self.use(tempfile.TemporaryDirectory()))
        self.pci = self.base / "pci"
        self.pci.mkdir()
        self.use(patch.object(profile, "PCI", self.pci))
        self.use(patch.multiple(
            worker, MOD=self.base / "module", DRIVER=self.base / "driver",
            HOLD=self.base / "active", RULE=self.base / "rules" / "isolate.rules",
            FW=self.base / "firmware", ROOT=self.base / "installed",
            MODULE=self.base / "installed" / "ua_apollo.ko",
        ))
        self.use(patch.multiple(
            trusted, MOD=worker.MOD, HOLD=worker.HOLD, RULE=worker.RULE,
            FW=worker.FW, ROOT=worker.ROOT,
        ))
        self.use(patch.object(worker, "check_tools"))
        self.use(patch.object(trusted.sp, "run", side_effect=AssertionError("unexpected command")))
