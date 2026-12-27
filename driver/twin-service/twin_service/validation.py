# SPDX-License-Identifier: GPL-2.0-only
"""Pure checks on PCI, journal, DSP, channel and PCM state."""

import re
import struct

from .profile import PINS, RATE, need

GEOM = (
    "registers: size 00004000 0000a9b9 00001fff 00ff51b0 "
    "base 000e0000 00092800 000c5000 08008e50 scratch 00000080 00000080 00008000"
)
BOOT = "Twin MkII boot words before ring setup: 0x00001c03 0x00000003"
RECEIPT = "DSP 1 teardown consumed: 2 stops, 5 releases since probe"


def surprise_removal(messages, bdf, raw_name=None):
    """One registered instance of our PCI function, followed by its surprise removal.

    Only use kernel messages from this boot since this load, with journalctl -o cat.
    This identifies a lost transport. It never certifies a normal shutdown.
    """
    prefix = f"ua_apollo {bdf}: "
    events = [
        row[len(prefix) :]
        for row in messages.split("\n")
        if row.startswith((prefix + "registered as ", prefix + "ua_remove:"))
    ]
    return (
        len(events) == 2
        and re.fullmatch(r"registered as /dev/ua_apollo[0-9]+", events[0]) is not None
        and (raw_name is None or events[0] == "registered as /dev/" + raw_name)
        and events[1] == "ua_remove: surprise=1"
    )


def verify_log(log, bdf, upstream=()):
    probe = f"ua_apollo {bdf}: Apollo Twin MkII: FPGA rev 0x9c0c852b"
    need(sum(probe in row for row in log.splitlines()) == 1, "missing or repeated MkII probe")
    # DMAR can omit the domain. Do not match the tail of a different domain.
    endpoint = {bdf, bdf[5:]}
    route = endpoint | set(upstream) | {port[5:] for port in upstream}
    for line in log.splitlines():
        slots = set(re.findall(
            r"(?<![\w:])(?:[0-9a-f]{4}:)?[0-9a-f]{2}:[01][0-9a-f]\.[0-7]\b", line.lower()
        ))
        link_error = route & slots and re.search(
            r"AER:|DPC:|replay timer|replay timeout|link (?:is )?down|Surprise Down", line, re.I
        )
        dma_error = endpoint & slots and re.search(r"(?:IOMMU|DMAR|AMD-Vi).*fault", line, re.I)
        if link_error or dma_error or re.search(
            r"ua_apollo.*(?:MISMATCH|leaking|device gone|PCIe error detected|"
            r"slot reset|I/O resumed|teardown not sent|"
            r"all.ones|0xffffffff|timeout|timed out|quarantin|not consumed|"
            r"not responding|disappeared|offline|abandon|ring full|fault|unproven|refused module)",
            line,
            re.I,
        ):
            raise RuntimeError("Kernel health check failed, leave driver alone")


def verify_config(config):
    if len(config) != 64 or struct.unpack_from("<HH", config) != (0x1A00, 2):
        raise RuntimeError("PCI identity lost")
    if struct.unpack_from("<HH", config, 44) != (0x1A00, 13):
        raise RuntimeError("PCI subsystem mismatch")
    cmd, status = struct.unpack_from("<HH", config, 4)
    if cmd == 0xFFFF or (cmd & 6) != 6 or status & 0xF900:
        raise RuntimeError("PCI command or status unsafe")


def check_map(text):
    for pattern in (
        r"io_map\s+1 \(descriptor layout(?:, auto)?\)",
        r"model\s+Apollo Twin MkII \(device type 0x92\)",
        r"public_type\s+0x12",
        r"rate\s+48000 Hz",
    ):
        if not any(re.fullmatch(pattern, line) for line in text.splitlines()):
            raise ValueError(f"expected {pattern}")
    if "last read not usable" in text or "stale" in text:
        raise ValueError("descriptor stale or invalid")
    for direction, ids in [("record", (1, 2, 0x901, 0x902)), ("playback", (0x901, 0x902))]:
        parts = text.split("\n" + direction + ": ")
        if len(parts) != 2:
            raise ValueError(f"missing or duplicate {direction} map")
        block = parts[1].split("\n\n")[0]
        head = re.match(r"(\d+) ALSA channels, DMA frame (\d+) slots, (S/PDIF|ADAT) mode", block)
        if not head:
            raise ValueError("unknown channel layout")
        count, stride = map(int, head.groups()[:2])
        if count != (10 if direction == "playback" else 16 if head[3] == "S/PDIF" else 22):
            raise ValueError(f"unexpected {direction} channel count")
        header = re.search(r"^" + direction + r" descriptor: (\d+) slots,", block, re.M)
        if not header:
            raise ValueError("missing descriptor")
        rows = re.findall(r"^\s*ch\s+(\d+)\s+slot\s+(\d+)\s+0x([\da-f]+)", block, re.M)
        slots = re.findall(r"^\s*slot\s+(\d+)\s+0x([\da-f]+)", block, re.M)
        if len(slots) != int(header[1]) or stride != len(slots) or len(rows) != count:
            raise ValueError("incomplete map or unexpected DMA stride")
        if [int(s[0]) for s in slots] != list(range(len(slots))):
            raise ValueError("descriptor slot numbering")
        for i, wanted in enumerate(ids):
            ch, slot, cid = rows[i]
            pos = int(slot)
            if (
                int(ch) != i
                or int(cid, 16) != wanted
                or pos >= len(slots)
                or int(slots[pos][1], 16) != wanted
                or sum(int(v, 16) == wanted for _, v in slots) != 1
            ):
                raise ValueError(f"{direction} channel {i} missing or ambiguous")


def require(pattern, data):
    if not re.search(pattern, data, re.M):
        raise RuntimeError("missing expected status " + pattern)


def desktop_layout(text):
    check_map(text)
    require("^record: 16 ALSA channels, DMA frame 34 slots, S/PDIF mode$", text)
    require("^playback: 10 ALSA channels, DMA frame 46 slots, S/PDIF mode$", text)


def healthy_transport(clock, dsp):
    require(r"^clock source\s+0x0c$", clock)
    require(r"^firmware rate info\s+0x00000201 \(rate index 2\)$", clock)
    if "0xffffffff" in dsp.lower() or "not live" in dsp:
        raise RuntimeError("Invalid register or inactive ring")
    rings = re.findall(
        r"^  (cmd |resp) ring: sw write (\d+), last pos \d+; hw "
        r"WRITE_PTR (\d+) DOORBELL (\d+) POSITION (\d+)$",
        dsp,
        re.M,
    )
    if [r[0] for r in rings] != ["cmd ", "resp"] * 2:
        raise RuntimeError("Missing ring state")
    for ring in rings:
        if len(set(ring[1:])) != 1 or int(ring[1]) >= 1024:
            raise RuntimeError("Unconsumed command or invalid ring position")

    require(r"^rate\s+48000 Hz ", clock)
    require(r"^clock locked\s+yes \(0 changes\)$", clock)
    require(r"^rate acks to the DSPs \(rate_ack_real=1\): [1-9]\d*, last 48000 Hz$", clock)
    require(r"^dsps\s+2 \(connected yes,", dsp)
    require(
        r"^error counters\s+xrun stops 0 \(\+0 for layout changes\), pcie errors 0, "
        r"AX faults 0, DSP error vectors 0, block-send errors 0 \(last kext result 0\)$",
        dsp,
    )


def transactions(block, dsp_index, live, stopped):
    """Only DSP 1 receives strip modules. Teardown adds one transaction."""
    if not dsp_index or not (live or stopped):
        tx, uploads, fills, specs, writes, stops, releases = 0, 0, 0, 0, 0, 0, 0
    elif live:
        tx, uploads, fills, specs, writes, stops, releases = 7, 5, 20, 2, 4, 0, 0
    else:
        tx, uploads, fills, specs, writes, stops, releases = 8, 5, 20, 2, 4, 2, 5
    expected = (f"  sent: transactions {tx}, uploads {uploads} (replies ok {uploads}, bad 0), "
                f"zero-fills {fills}, memspecs {specs}, writes {writes}, stops {stops}, "
                f"releases {releases}, timeouts 0")
    need([s for s in block.splitlines() if s.startswith("  sent:")] == [expected],
         f"unexpected DSP {dsp_index} transaction counts")


def log_check(log, bdf, stopped=False, finished=False, *, upstream=()):
    verify_log(log, bdf, upstream)
    lines = [line for line in log.splitlines() if "ua_apollo " + bdf + ":" in line]
    log = "\n".join(lines)
    for word in (
        BOOT,
        "2 DSP(s) polled, 0 not ready",
        "all 2 DSPs connected",
        "mixer firmware stage skipped",
        "cold start, DSPs this driver may use: 0x3",
        "rate ack 48000 Hz",
        "registered as /dev/ua_apollo",
    ):
        need(sum(word in line for line in lines) == 1, "missing or repeated " + word)
    need(
        not re.search(
            "failed|refused|not ready after|not responding|ring was full|incomplete|not queued|"
            "reconnect|suspend|resum|rate change|not accepted|not sent|aborted|storm detected",
            log,
            re.I,
        ),
        "unexpected driver message",
    )
    need(
        not re.search(
            "surprise=1|retrying|reset failed|reprogramming|MISMATCH|leaking|device gone",
            log,
            re.I,
        ),
        "unexpected recovery",
    )
    need(sum("ua_remove:" in line for line in lines) == int(finished), "unexpected remove")
    for text in ("queued 2 stops and 5 releases (manual stop)", RECEIPT):
        need(sum(text in line for line in lines) == int(stopped), "teardown evidence " + text)
    if finished:
        need(
            stopped
            and "ua_remove: surprise=0" in log
            and log.index(RECEIPT) < log.index("ua_remove:"),
            "unclean remove",
        )
    if stopped:
        need(log.index("queued 2 stops") < log.index(RECEIPT), "wrong teardown order")


def state(clock, dsp, host, live, stopped=False):
    need(not (live and stopped), "invalid state")
    healthy_transport(clock, dsp)

    require(
        r"^plug-in host\s+plugin_host=0, active, epoch " + ("3" if stopped else "2") + "$", host
    )
    require(r"^transactions: 0 held \(0 bytes\), 0 awaiting replies, 0 leaked$", host)
    require(r"^catalog: 5 module\(s\)$", host)
    require(r"^instances: 0$", host)
    require(
        r"^input strips\s+on \(input_strips=1, mask 0x3, virtual 0x0, form sdk\), state "
        + ("live" if live else "idle")
        + "$",
        dsp,
    )
    need(not re.search("quarantin|last failure|unproven", host + dsp, re.I), "host fault")
    started = int(live or stopped)
    require(rf"^  passes {started}, completed {started}, teardowns {int(stopped)}, "
            rf"failures 0, rate {RATE * started} Hz$", dsp)
    if live:
        require(r"^  DSP 1: owned by this driver, boot word ", dsp)
    for i, boot in enumerate(("00001c03", "00000003")):
        require(rf"^DSP {i}: owned, boot word 0x{boot}:", host)
        block = host.split(f"DSP {i}: owned,")[1].split("\nDSP ")[0]
        need(GEOM in block, "memory geometry")
        parts = dsp.split(f"\ndsp {i}:")
        need(len(parts) == 2, "missing or repeated DSP state")
        part = parts[1].split("\ndsp ")[0]
        expected = (
            [("10000000" if i else "00000400")]
            + re.findall(r"[0-9a-f]{8}", GEOM)
            + [("0008000b" if i else "00081c0b")]
        )
        actual = re.findall(
            r"^  \+0x(?:000|010|014|018|01c|184|188|18c|190|194|198|19c|1a4) .*?0x([0-9a-f]{8})$",
            part,
            re.M,
        )
        need(actual == expected, "unexpected live DSP registers")
        transactions(block, i, live, stopped)
        if live:
            require(rf"^dsp {i}: .*rings allocated$", dsp)
            require(rf"^  strip {i}: input {i+1} \(DSP input {i}\), instance 0x[0-9a-f]+, live ", dsp)
        else:
            need(
                len(re.findall(r"^  pool [0-3]: .* used 0 .* allocations 0 holds 0$", block, re.M))
                == 4,
                "busy pools",
            )
    dest = 0xE0000
    for (k, p), words in zip(PINS.items(), (0x6C, 0x1F0, 0x130, 0x16, 0x40)):
        if live:
            require(rf"^  module 0x{k}: resident at 0x{dest:05x}$", dsp)
        require(
            rf"^  module 0x{k} arch 2 kind 0, .*sha256 {p[:16]}\.\., users 1, resident:"
            + (f" DSP 1 @0x{dest:05x}" if live else "")
            + "$",
            host,
        )
        dest += words


def control_count(text, *, started=True):
    """Cached mailbox result. Direct sends share the interlock, not the count."""
    rows = [s for s in text.splitlines() if s.startswith("controls ")]
    if not started:
        need(not rows, "unexpected earlier control session")
        return 0
    pattern = r"controls attempted (\d+) published \1 verified \1 busy 0 invalid 0"
    match = len(rows) == 1 and re.fullmatch(pattern, rows[0])
    need(match, "missing or unconfirmed panel transaction")
    return int(match[1])


def idle_periods(text):
    """The privileged gates run only before or after a single duplex start."""
    rows = [line.split() for line in text.splitlines()]
    need(all(len(row) == 2 for row in rows), "malformed period counters")
    stats = dict(rows)
    need(len(stats) == len(rows), "duplicate period counters")
    generation = stats.get("transport_gen")
    need(generation in ("0", "1"), "invalid transport_gen")
    for name, value in [
        ("transport", 0),
        ("period_irq", 0),
        ("rate", RATE),
        ("buffer_frames", 8192),
        ("fallbacks", 0),
        ("irq_dead", 0),
        ("stops", 0),
    ]:
        need(stats.get(name) == str(value), "unexpected " + name)
    for label in ("rec", "play"):
        need(stats.get("owner_" + label) == "idle", "unexpected " + label + " owner")
        if generation == "1":
            need(
                re.fullmatch(r"[1-9]\d*", stats.get("elapsed_hrtimer_" + label, "")),
                "no " + label + " periods",
            )
    return generation == "1"


def parked(text, live):
    # MON level and mute remain visible while the knob controls HP or a preamp.
    quiet_for_shutdown(text, live)
    require(r"^monitor raw 0 mute 1 dim 0 mono 0$", text)
    require(r"^altmon_select\s+0$", text)
    for n in (1, 2):
        require(rf"^input {n} line 1 phantom 0 gain [0-9]+ hiz1 0$", text)
        require(rf"^switches {n} .* link 0$", text)


def quiet_for_shutdown(text, live):
    """After PCM closure, verify mute and routing without resetting physical controls."""

    def fields(name, pattern, count=1):
        # Count all rows for the field, including malformed duplicates.
        rows = re.findall(rf"^[ \t]*{name}\b.*$", text, re.M)
        matches = [re.fullmatch(name + r"[ \t]+" + pattern, row) for row in rows]
        need(len(rows) == count and all(matches), "invalid or ambiguous " + name)
        return matches

    need("invalid mixer readback" not in text and "no mixer readback" not in text, "bad readback")
    fields("readback", r"generation [1-9][0-9]*")
    fields("headphone_focus", "(?:monitor|headphone|unset)")
    fields("selected_input", "[01]")
    fields("altmon_select", "[0-3]")
    fields("direct", "monitor off" if live else "monitor unknown")
    (mon,) = fields(r"monitor[ \t]+raw", r"([0-9]{1,3}) mute 1 dim [01] mono [01]")
    (hp,) = fields("headphone", r"raw ([0-9]{1,3}) talk 0")
    need(max(int(mon[1]), int(hp[1])) <= 192, "invalid output level")
    fields("meter words", r"[0-9a-f]{8} [0-9a-f]{8}")
    switches = fields("switches", r"([12]) pad [01] lowcut [01] phase [01] link [01]", 2)
    inputs = fields("input", r"([12]) line [01] phantom [01] gain ([0-9]{1,2}) hiz1 ([01])", 2)
    for channel, (switch, source) in enumerate(zip(switches, inputs), 1):
        need(switch[1] == source[1] == str(channel), "ambiguous preamp")
        need(source[2] == "0" or 10 <= int(source[2]) <= 65, "invalid preamp gain")
    need(inputs[0][3] == inputs[1][3], "inconsistent Hi-Z")
