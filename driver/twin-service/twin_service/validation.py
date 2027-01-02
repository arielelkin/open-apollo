# SPDX-License-Identifier: GPL-2.0-only
"""Pure checks on PCI, journal, DSP, channel and PCM state."""

import re
import struct
from typing import NamedTuple

from .profile import INPUT_FX, INPUT_FX_CODES, NEVE88, PAIRED, PINS, PRECISION, RATE, need, valid_chain

GEOM = (
    "registers: size 00004000 0000a9b9 00001fff 00ff51b0 "
    "base 000e0000 00092800 000c5000 08008e50 scratch 00000080 00000080 00008000"
)
BOOT = "Twin MkII boot words before ring setup: 0x00001c03 0x00000003"
RECEIPT = "DSP 1 teardown consumed: 2 stops, 5 releases since probe"
VERIFIED = "MkII idle clock verified at 48000 Hz"


class Clock(NamedTuple):
    """Firmware rate and the single stopped clock transaction, if any."""
    rate: int
    changes: int = 0
    status: int = 0

    def bits(self):
        return tuple((self.status >> bit) & 1 for bit in (5, 22, 4))


NATIVE = Clock(RATE)
COLD = Clock(44100)


class Charge(NamedTuple):
    """Extra DSP 1 work, including the final release, from the pinned recipe."""
    render_id: int
    modules: int
    fills: int
    transactions: int
    writes: int


class PhysicalProfile(NamedTuple):
    """Pinned startup (REC) and per-control SERVICE costs, including tap checks."""
    startup: Charge
    canceled_tx: int
    before_write: int  # Coefficient reads completed even on a clean refusal.
    edits: tuple  # (transactions, WRITE blocks) per logical knob


# One label per distinct additional module in the pinned Mic recipes.
# Repetitions and cross-family sharing both contribute a single upload.
_INPUT_MODULES = {
    "pchannel": (57, 63, 36, 35, 2, 8, 34, 64, 65, 6),
    "pdelay": (57, 66, 67, 68, 6, 2, 69),
    "pdelayl": (57, 66, 67, 68, 6, 2, 69),
    "preflect": (57, 70, 71, 72, 16, 69, 67),
    "1176": (1, 2, 3),
    "neve88legacy": (4, 5, 6, 7, 2, 8, 9, 10),
    "neve88": (11, 6, 12, 13, 14, 2, 15, 5, 16, 7, 8, 17, 18, 19),
    "gray": (20, 6, 12, 13, 14, 2, 21, 22, 19, 23),
    "maag": (24,),
    "eqp": (25, 26, 27, 12, 28, 2, 14),
    "silver": (20, 6, 12, 13, 14, 2, 21, 22, 19, 29),
    "la2": (20, 6, 12, 13, 14, 2, 21, 22, 19, 30),
    "la2a": (31, 32, 2),
    "1176se": (33, 34, 35, 8, 36, 2, 37),
    "reva": (38, 12, 13, 6, 5, 2, 34, 14, 19, 39, 40),
    "ae": (38, 12, 13, 6, 5, 2, 34, 14, 19, 39, 41),
    "reve": (38, 12, 13, 6, 5, 2, 34, 14, 19, 39, 62),
    "helios": (42, 43, 27, 12, 28, 2, 14),
    "pultecpro": (44, 45, 27, 12, 28, 2, 14),
    "ua610b": (46, 6, 12, 13, 2, 21, 15, 16, 47, 19),
    "inflator": (48,),
    "envolution": (49,),
    "raw": (50, 51),
    "subsynth": (52,),
    "moogxl": (53, 54, 55, 56, 12, 13, 2, 57, 19, 21),
    "moogse": (58, 59, 56, 16, 57, 2, 60),
    "moog": (58, 61, 56, 16, 57, 2, 55, 12, 13, 60, 19),
}


INPUT_MAXIMA = {
    "pchannel": (32768,) * 8, "pdelay": (32768,) * 4, "pdelayl": (32768,) * 4, "preflect": (32768,) * 4,
    "1176": (32768, 32768, 32768, 32768, 4),
    "gray": (32768, 32768, 1, 32768),
    "maag": (20, 20, 20, 20, 20, 20, 5, 1),
    "eqp": (32768, 3, 32768),
    "silver": (32768, 32768, 1, 32768),
    "la2": (32768, 32768, 32768),
    "la2a": (32768, 32768, 1),
    "1176se": (32768, 32768, 32768, 32768, 4),
    "reva": (32768, 32768, 32768, 32768, 10),
    "ae": (32768, 32768, 32768, 32768, 10),
    "reve": (32768, 32768, 32768, 32768, 10),
    "helios": (7, 32768, 1, 10, 1, 32768),
    "pultecpro": (32768, 3, 32768, 6, 10, 32768, 32768),
    "ua610b": (4, 10, 10, 1, 32768),
    "inflator": (32768, 32768, 32768, 32768, 1, 1, 1),
    "envolution": (32768,) * 5 + (1, 32768, 1, 32768, 32768, 32768, 32768, 1, 32768, 1, 1,
                                    32768, 32768, 32768),
    "raw": (32768, 32768, 32768, 32768, 1),
    "subsynth": (10000,) * 8 + (3, 1) + (10000,) * 6,
    "moogxl": (32768, 32768, 3, 3, 32768, 1, 32768, 1, 32768, 32768, 32768, 32768, 32768,
               32768, 14, 1, 6, 1, 6, 32768, 32768, 32768),
    "moogse": (32768, 32768, 1, 2, 32768, 32768, 32768, 1, 32768, 32768, 32768, 32768, 32768, 1, 5),
    "moog": (32768, 32768, 1, 2, 32768, 32768, 32768, 1, 32768, 32768, 32768, 32768, 32768, 1, 5, 1),
}


INPUT_COST = {
    "pchannel": PhysicalProfile(Charge(2062, 10, 11, 49, 18), 36, 5,
                                (*((13, 3),) * 4, (12, 5), (13, 3), (13, 3), (15, 6))),
    "pdelay": PhysicalProfile(Charge(2063, 7, 13, 38, 12), 27, 3, ((11, 5), (11, 5), (10, 3), (10, 3))),
    "preflect": PhysicalProfile(Charge(2061, 7, 34, 64, 23), 42, 14, ((22, 5), (22, 5), (22, 4), (21, 3))),
    "gray": PhysicalProfile(Charge(2130, 10, 18, 64, 32), 51, 5, ((15, 7), (13, 3), (13, 3), (12, 3))),
    "maag": PhysicalProfile(Charge(2153, 1, 20, 45, 36), 36, 1,
                            (*((7, 1),) * 5, (8, 2), (8, 2), (7, 1))),
    "eqp": PhysicalProfile(Charge(2067, 7, 19, 41, 14), 29, 4, ((12, 3),) * 3),
    "la2": PhysicalProfile(Charge(2130, 10, 18, 64, 32), 51, 5, ((15, 7), (13, 3), (12, 3))),
    "la2a": PhysicalProfile(Charge(2075, 3, 15, 42, 18), 32, 2, ((8, 6),) * 3),
    "1176se": PhysicalProfile(Charge(2070, 7, 14, 44, 12), 30, 6,
                              ((15, 8), (15, 8), (12, 1), (12, 1), (17, 22))),
    "reva": PhysicalProfile(Charge(2120, 11, 18, 71, 31), 50, 13,
                            ((31, 50), (31, 50), (31, 100), (31, 100), (31, 50))),
    "helios": PhysicalProfile(Charge(2077, 7, 19, 41, 16), 29, 4, ((13, 7),) * 6),
    "pultecpro": PhysicalProfile(Charge(2076, 7, 19, 42, 16), 29, 5,
                                 (*((14, 3),) * 4, *((13, 3),) * 3)),
    "ua610b": PhysicalProfile(Charge(2122, 10, 26, 109, 30), 69, 32,
                              ((62, 37), (46, 24), (46, 24), (39, 5), (39, 5))),
    "inflator": PhysicalProfile(Charge(2121, 1, 14, 29, 14), 20, 1, ((7, 10),) * 7),
    "envolution": PhysicalProfile(Charge(2204, 1, 14, 31, 15), 20, 3, ((11, 32),) * 19),
    "raw": PhysicalProfile(Charge(2169, 2, 24, 54, 19), 29, 17,
                           ((34, 16), (23, 1), (26, 6), (26, 6), (23, 1))),
    "subsynth": PhysicalProfile(Charge(2226, 1, 20, 95, 35), 79, 8, (
        (14, 1), (14, 1), (15, 2), (14, 1), (15, 2), (14, 1), (15, 2), *((14, 1),) * 7, (15, 2), (15, 2))),
    "moogxl": PhysicalProfile(Charge(2222, 10, 20, 85, 42), 59, 18, (
        (25, 2), (25, 2), (26, 5), (26, 5), (25, 2), (24, 1), (24, 2), (26, 6),
        (25, 4), (25, 4), (24, 1), (24, 1), (24, 2), (24, 2), (24, 4), (25, 4),
        (24, 1), (25, 4), (24, 1), (25, 2), (25, 6), (25, 6))),
    "moogse": PhysicalProfile(Charge(2091, 7, 17, 46, 17), 33, 5, (
        (11, 1), (14, 17), *((13, 16),) * 5, *((11, 1),) * 4, (11, 2), (11, 1), (11, 2), (11, 2))),
    "moog": PhysicalProfile(Charge(2091, 11, 21, 58, 25), 45, 5, (
        (11, 1), (11, 1), *((13, 16),) * 5, *((11, 1),) * 4, (11, 2), (11, 1), (11, 2), (11, 2), (13, 16))),
    "1176": PhysicalProfile(Charge(2054, 3, 16, 52, 18), 31, 13, ((31, 32),) * 5),
    # Per-index pre-checks, one submission, post-checks and four tap checks.
    # Preserve the same logical order as the independently pinned class and bank.
    "neve88legacy": PhysicalProfile(Charge(2080, 8, 13, 53, 18), 35, 10, (
        *((18, 4),) * 4, (23, 41),
        (21, 29), (21, 16), (19, 14), (19, 14), (22, 30), (16, 1), (16, 1),
        (21, 29), *((19, 14),) * 5, (16, 2), (22, 16),
        *((18, 4),) * 4, (21, 29), (21, 29), (19, 14), (19, 14), *((18, 4),) * 10)),
    "neve88": PhysicalProfile(Charge(2190, 14, 38, 119, 35), 82, 29, (
        (54, 16), (38, 3), (38, 3), (53, 16), (37, 7),
        (37, 7), (35, 4), (35, 3), (36, 3), (36, 4), (35, 1), (35, 1),
        (37, 7), *((35, 3),) * 5, (35, 2), (36, 4),
        *((36, 3),) * 4, (37, 7), (37, 7), (35, 3), (35, 3),
        *((54, 16),) * 3, *((38, 3),) * 4, *((53, 16),) * 3, (35, 3))),
}
INPUT_COST["pdelayl"] = INPUT_COST["pdelay"]
INPUT_COST["silver"] = INPUT_COST["gray"]
INPUT_COST["ae"] = INPUT_COST["reva"]
# Two independent reads of the running block size before factory verification.
INPUT_COST["reve"] = INPUT_COST["reva"]._replace(startup=Charge(2120, 11, 18, 73, 31))


# The diagnostic classes require an empty host and use their exact DSP
# identity in the placement receipt, even for a collection license.
_ISOLATED = {"bx20st": 2181, "reve": 2120, **{key: render for key, (_, render) in PRECISION.items()}}


class Insert(NamedTuple):
    """One insert attempt and optional history for this desktop session."""
    queries: int = 0
    inserts: int = 0
    bound: bool = False
    edits: int = 0
    polls: int = 0
    charge: Charge | None = None
    handle: int | None = None
    sequence: int = 0
    key: str = ""
    lanes: int = 1
    lane: int = 0
    shared_uploads: int = 0
    shared_releases: int = 0
    events: tuple = ()
    quota: bool = False  # Granted, rolled back before upload, no handle or placement.
    previous: tuple = ()  # Immutable snapshots of retired generations and clean denials.
    canceled: bool = False  # Placed, never started, retired immediately.
    input_edits: tuple = ()  # Empty for fixed profiles, otherwise one count per control.
    input_refusals: int = 0
    additional: tuple = ()
    other_refusals: tuple = ()

    def check_input(self, lanes):
        need(lanes == 4 and self.key in INPUT_FX and self.lane in (0, 1)
             and self.sequence > 0 and self.edits >= 0 and self.polls >= 0
             and self.input_refusals >= 0 and (self.bound or not (self.edits or self.polls or self.input_refusals)),
             "invalid physical input placement")
        need(valid_chain((INPUT_FX[self.key], *self.additional)), "invalid physical chain")
        if self.queries == 1 or self.quota:
            need(self.queries == 1 + self.quota and self.handle is None
                 and not (self.inserts or self.bound or self.canceled), "invalid input denial")
            return
        need(self.queries == 2 and self.handle and self.handle > 0
             and self.inserts in (0, 1) and self.bound == (not self.canceled)
             and (not self.canceled or (self.inserts and self.shared_uploads == self.shared_releases))
             and self.charge and 0 <= self.shared_uploads <= self.charge.modules
             and 0 <= self.shared_releases <= self.charge.modules,
             "unconfirmed input placement")
        self.usage()

    def check_cancellation(self, lanes):
        if self.key in INPUT_FX:
            need(self.canceled, "unconfirmed input cancellation")
            self.check_input(lanes)
            return
        need(lanes == 4 and self.key == "bx20st" and self.lane == 0
             and self.sequence > 0 and self.handle is not None and self.handle > 0 and not self.quota
             and self.queries == 2 and self.inserts == 1 and not (self.bound or self.edits or self.polls)
             and self.charge and self.charge.render_id == PAIRED[self.key].render_id
             and self.shared_uploads == self.shared_releases == 0,
             "unconfirmed staged cancellation")

    def attempts(self):
        return (*self.previous, self)

    def releases(self):
        return sum(item.usage().modules - item.shared_releases for item in self.attempts() if item.inserts)

    def lane_events(self):
        # Reconstruct the interleaved timeline independently of retirement order.
        items = {item.sequence: item for item in self.attempts() if item.queries == 2 and not item.quota}
        active, seen, releases = {}, set(), 0
        last_load = 0
        lines = []
        for index, (seq, placed) in enumerate(self.events):
            need(seq in items, "unknown insert sequence")
            item = items[seq]
            handle, lane = item.handle, item.lane
            paired = item.key in PAIRED
            if paired:
                need(self.lanes == 4 and lane in (0, 2)
                     and item.usage().render_id == PAIRED[item.key].render_id,
                     "invalid stereo placement")
            # Physical overlays share the four-unit budget but never own a
            # Virtual channel. Reconstruct occupancy by actual DSP input.
            dsp_input = lane if item.key in INPUT_FX else 24 + lane
            if item.key in INPUT_FX:
                item.check_input(self.lanes)
            rails = (dsp_input, dsp_input + 1) if paired else (dsp_input,)
            if placed:
                title = item.key.split("-")[0]
                if title in _ISOLATED:
                    need(self.lanes == 4 and not active and not item.additional and
                         (item.key in INPUT_FX or lane == 0) and item.usage().render_id == _ISOLATED[title],
                         "invalid isolated insert placement")
                need(not any(items[s].key.split("-")[0] in _ISOLATED for s in active.values()),
                     "unexpected peer for isolated insert")
                need(seq > last_load and handle and handle not in seen and lane in range(self.lanes)
                     and not active.keys() & set(rails), "duplicate lane placement")
                used = len(active) + sum(len(items[s].additional) for s in set(active.values()))
                need(used + len(rails) + len(item.additional) <= self.lanes, "insert capacity exceeded")
                last_load = seq
                seen.add(handle)
                active.update(dict.fromkeys(rails, seq))
                lines.append(f"plug-in host: plug-in {item.usage().render_id:#x} instance {handle} "
                             "placed on DSP 1 (not routed)")
                if item.canceled:
                    item.check_cancellation(self.lanes)
                    need(index + 1 < len(self.events) and self.events[index + 1] == (seq, False),
                         "delayed staged retirement")
                else:
                    lines.append(f"plug-in host: instance {handle} started on its DSP input")
            else:
                need(all(active.pop(r, None) == seq for r in rails) and item.inserts, "stale lane retirement")
                released = item.usage().modules - item.shared_releases
                releases += released
                if released or not item.canceled:
                    lines.append(release_receipt(releases))
                lines.append(f"plug-in host: instance {handle} retired on DSP input {dsp_input}")
        need(len(seen) == len(items) and releases == self.releases()
             and set(active.values()) == {s for s, i in items.items() if not i.inserts},
             "incomplete insert history")
        return lines

    def marker(self):
        if self.lanes > 1:
            lines = self.lane_events()
            return lines[-1] if lines else "registered as "
        for item in reversed(self.attempts()):
            if item.inserts:
                return insert_receipt(self)
            if item.queries == 2:
                return "plug-in host: instance " + (str(item.handle) + " " if item.handle else "")
        return "registered as "

    def chain_usage(self):
        """Check total work independently of the owner's command stream."""
        codes = (INPUT_FX[self.key], *self.additional)
        need(valid_chain(codes) and len(self.other_refusals) == len(self.additional), "invalid chain receipt")
        names = [INPUT_FX_CODES[c].split("-")[0] for c in codes]
        profiles = [INPUT_COST[name] for name in names]
        modules = len({label for name in names for label in _INPUT_MODULES[name]})
        # One carrier (10 rows, 7 writes plus MON), one CREATE and
        # one teardown. Omit repeated head/strip reads (8 pre, 4 post).
        extra = len(self.additional)
        fills = sum(p.startup.fills for p in profiles) - 10 * extra
        writes = sum(p.startup.writes for p in profiles) - 7 * extra + self.key.endswith("-mon")
        tx = modules - (11 if self.canceled else 16) * extra
        need(sum(self.input_edits) == self.edits and min(self.input_edits, default=-1) >= 0
             and ("1176" in names or NEVE88.intersection(names) or not self.polls), "invalid chain controls")
        offset = 0
        for p, refused in zip(profiles, (self.input_refusals, *self.other_refusals)):
            need(refused >= 0, "invalid chain refusal")
            tx += (p.canceled_tx if self.canceled else p.startup.transactions) - p.startup.modules
            tx += refused * p.before_write
            for count, (reads, blocks) in zip(self.input_edits[offset:], p.edits):
                tx += count * (reads + 2 * extra)  # Verify all IDs and taps.
                writes += count * blocks
            offset += len(p.edits)
        need(offset == len(self.input_edits), "invalid chain edit counts")
        return Charge(profiles[0].startup.render_id, modules, fills, tx + self.polls, writes)

    def usage(self):
        if self.additional:
            need(self.charge == self.chain_usage(), "unexpected input chain charge")
        elif self.key in INPUT_FX:
            key, mode = self.key.split("-")
            profile = INPUT_COST[key]
            start = profile.startup
            tx = profile.canceled_tx if self.canceled else start.transactions
            writes = start.writes + (mode == "mon")
            if self.input_edits:
                need(len(self.input_edits) == len(profile.edits) and min(self.input_edits) >= 0
                     and sum(self.input_edits) == self.edits and (key == "1176" or key in NEVE88 or not self.polls),
                     "invalid input controls")
                tx += self.input_refusals * profile.before_write
                for count, (reads, blocks) in zip(self.input_edits, profile.edits):
                    tx += count * reads
                    writes += count * blocks
            else:
                need(key == "1176" and not (self.edits or self.polls or self.input_refusals), "unexpected fixed insert")
                if not self.canceled:
                    tx -= 13  # Original fixed profile skips coefficient verification.
            need(self.charge == start._replace(transactions=tx + self.polls, writes=writes),
                 "unexpected input insert charge")
        if self.charge is not None:
            # An unrouted stage sharing every module needs no DSP teardown.
            if self.canceled and self.shared_releases == self.charge.modules:
                return self.charge._replace(transactions=self.charge.transactions - 1)
            return self.charge
        # Fixed 1176LN startup and DESTROY. Binding reads 13 regions.
        # A change reads these regions before and after the batch.
        return Charge(2054, 3, 12, 93 + 13 * self.bound + 27 * self.edits + self.polls,
                      78 + 32 * self.edits)

    def sent(self, dsp, live, stopped):
        if not dsp:
            return sum(item.queries for item in self.attempts()), 0, 0, 0, 0, 0, 0
        if not (live or stopped):
            return (0,) * 7
        # Five shared modules, two analog strips and one strip per Virtual channel.
        strips = 2 + self.lanes
        tx, uploads, fills, specs, writes = 5 + strips, 5, 20 + 6 * self.lanes, strips, 2 * strips
        for item in self.attempts():
            if not item.inserts:
                continue
            effect = item.usage()
            tx += effect.transactions - item.shared_uploads
            uploads += effect.modules - item.shared_uploads
            fills += effect.fills
            specs += 1
            writes += effect.writes
        return tx + stopped, uploads, fills, specs, writes, strips * stopped, self.releases() + 5 * stopped


def receipt(insert):
    if insert is None:
        return RECEIPT
    return f"DSP 1 teardown consumed: {2 + insert.lanes} stops, {5 + insert.releases()} releases since probe"


def insert_receipt(insert):
    return release_receipt(insert.releases())


def release_receipt(count):
    return f"DSP 1 teardown consumed: 0 stops, {count} releases since probe"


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


def check_map(text, *, insert=False, lanes=1):
    need(lanes == 1 or (insert and lanes in (2, 4)), "unsupported lane count")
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
    capture = (1, 2, 0x901, 0x902)
    playback = (0x901, 0x902)
    if insert:
        virtual = tuple(range(0x701, 0x701 + lanes))
        capture += virtual
        playback += (0xa03, 0xa04) + virtual
    for direction, ids in [("record", capture), ("playback", playback)]:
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
                or (insert and i >= 4 and pos != i + (14 if direction == "record" else 16))
            ):
                raise ValueError(f"{direction} channel {i} missing or ambiguous")


def require(pattern, data):
    if not re.search(pattern, data, re.M):
        raise RuntimeError("missing expected status " + pattern)


def desktop_layout(text, *, insert=False, lanes=1):
    check_map(text, insert=insert, lanes=lanes)
    require("^record: 16 ALSA channels, DMA frame 34 slots, S/PDIF mode$", text)
    require("^playback: 10 ALSA channels, DMA frame 46 slots, S/PDIF mode$", text)


def healthy_transport(clock, dsp, *, expected=NATIVE):
    def field(name, pattern, skip=()):
        rows = [s for s in clock.splitlines() if s.startswith(name) and not s.startswith(skip)]
        need(len(rows) == 1 and re.fullmatch(pattern, rows[0][len(name):]),
             "unexpected clock field " + name)

    # The host stays at 48 kHz even when the cold firmware selected index 1.
    field("clock source", r"\s+0x0c", ("clock source menu ",))
    field("rate", r"\s+48000 Hz \(index 2\)", ("rate mask ", "rate acks "))
    field("firmware rate info", r"\s+0x00000101 \(rate index 1\)" if expected == COLD
          else r"\s+0x00000201 \(rate index 2\)")
    field("clock locked", rf"\s+yes \({expected.changes} changes\)")
    field("rate acks", rf" to the DSPs \(rate_ack_real=1\): {1 + bool(expected.status)}, "
          rf"last {expected.rate} Hz")
    if expected != NATIVE:
        field("rate mask", r" 0xC08C\[7:0\]\s+0x7e")
        field("source mask", r" 0xC08C\s+0x1421")
        field("adopt_fw_rate", "=0")
        field("AX_CONTROL fault flags", r": bit 7 seen 0 times, bit 8 seen 0 times "
              r"\(latched now: 0x0\)")
        b5, b22, b4 = expected.bits()
        field("clock acks", rf" \(clock_ack_bit5=0\): bit5 {b5}  bit22 {b22}  bit4 {b4}  "
              rf"last status 0x{expected.status:08x}")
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

    require(r"^dsps\s+2 \(connected yes,", dsp)
    require(
        r"^error counters\s+xrun stops 0 \(\+0 for layout changes\), pcie errors 0, "
        r"AX faults 0, DSP error vectors 0, block-send errors 0 \(last kext result 0\)$",
        dsp,
    )
    return [int(r[1]) for r in rings]


def transactions(block, dsp_index, live, stopped, insert=None):
    """Only DSP 1 receives strip modules. Teardown adds one transaction."""
    if insert is not None:
        tx, uploads, fills, specs, writes, stops, releases = insert.sent(dsp_index, live, stopped)
    elif not dsp_index or not (live or stopped):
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


def clock_history(lines, preflight, primed):
    """Require the complete ordered clock history for just this probe."""
    events = [s for s in lines if s.startswith((
        "rate ack", "registered as ", "clock ack", "MkII idle clock",
        "clock locked", "clock lost lock", "clock change",
    ))]
    need(len(events) >= 2 and re.fullmatch(r"registered as /dev/ua_apollo[0-9]+", events[1]),
         "unexpected clock or registration order")
    if not primed and events[0] == "rate ack 48000 Hz to the DSPs (connect)":
        need(len(events) == 2, "unexpected clock event")
        return NATIVE
    need((preflight or primed) and events[0] == "rate ack 44100 Hz to the DSPs (connect)",
         "unexpected connect clock")
    if not primed:
        need(len(events) == 2, "unexpected idle clock event")
        return COLD
    need(len(events) in (5, 7), "missing or repeated clock event")
    changes = len(events) - 5
    ack = re.fullmatch(r"clock ack: notif_status=0x([0-9a-f]{8}) "
                       r"\(bit5=([01]) bit22=([01]) bit4=([01])\) after \d+ ms", events[2])
    need(ack, "missing clock acknowledgment")
    clock = Clock(RATE, changes, int(ack[1], 16))
    need(clock.status != 0xffffffff and any(clock.bits())
         and clock.bits() == tuple(map(int, ack.groups()[1:])), "invalid clock acknowledgment")
    if changes:
        need(events[3:5] == ["clock lost lock (rate info 0x00000100)",
                             "clock locked (rate info 0x00000201)"], "unexpected clock lock history")
    need(events[-2:] == ["rate ack 48000 Hz to the DSPs (MkII idle clock)",
                         f"{VERIFIED} ({changes} changes)"], "unverified idle clock")
    return clock


def log_check(log, bdf, stopped=False, finished=False, *, upstream=(), preflight=False, primed=False,
              insert=None):
    verify_log(log, bdf, upstream)
    prefix = f"ua_apollo {bdf}: "
    lines = [line[len(prefix):].lstrip() for line in log.splitlines() if line.startswith(prefix)]
    log = "\n".join(lines)
    clock = clock_history(lines, preflight, primed)
    if clock == COLD:
        need(not stopped and not re.search(r"MkII PCM|input strips: (?!enabled for )", log),
             "unexpected activity before clock setup")
    for word in (
        BOOT,
        "2 DSP(s) polled, 0 not ready",
        "all 2 DSPs connected",
        "mixer firmware stage skipped",
        "cold start, DSPs this driver may use: 0x3",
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
    queued = f"queued {2 + insert.lanes if insert is not None else 2} stops and 5 releases (manual stop)"
    consumed = receipt(insert)
    if insert is not None:
        # A fenced instance removal must precede strip retirement. Count
        # releases cumulatively since the cold probe, including the effect.
        events = [s for s in lines if "teardown" in s or "instance " in s
                  or s.startswith("input strips: queued")]
        expected = insert.lane_events() if insert.lanes > 1 else []
        releases = 0
        for item in insert.attempts() if insert.lanes == 1 else ():
            if item.queries != 2:
                continue
            index = len(expected)
            placed = index < len(events) and re.fullmatch(
                rf"plug-in host: plug-in {item.usage().render_id:#x} instance ([1-9]\d*) placed on DSP 1 \(not routed\)",
                events[index])
            need(placed and (item.handle is None or item.handle == int(placed[1])),
                 "missing insert placement")
            expected += [events[index], f"plug-in host: instance {placed[1]} started on its DSP input"]
            if item.inserts:
                releases += item.usage().modules
                expected.append(release_receipt(releases))
        if stopped:
            expected += ["input strips: " + queued, consumed]
        need(events == expected, "unexpected instance or teardown order")
    for text in (queued, consumed):
        need(sum(text in line for line in lines) == int(stopped), "teardown evidence " + text)
    if finished:
        need(
            (stopped or clock == COLD)
            and "ua_remove: surprise=0" in lines
            and log.index(consumed if stopped else "registered as ") < log.index("ua_remove:"),
            "unclean remove",
        )
    if stopped:
        need(log.index(queued) < log.index(consumed), "wrong teardown order")
    return clock


def state(clock, dsp, host, live, stopped=False, *, expected=NATIVE, insert=None):
    need(not (live and stopped), "invalid state")
    need(expected != COLD or not (live or stopped), "strips require 48000 Hz")
    positions = healthy_transport(clock, dsp, expected=expected)
    if expected != NATIVE and not (live or stopped):
        need(positions == ([3, 0, 2, 0] if expected == COLD else [4, 0, 3, 0]),
             "unexpected idle ring positions")
        require(r"^bus_enable\s+mask 0x7f enabled, known 0x00$", dsp)
        require(r"^bus_coef_cache\s+0 of 448 cells, 0 replay\(s\)$", dsp)

    virtual = (1 << insert.lanes) - 1 if insert is not None else 0
    if insert is not None:
        need(insert.lanes in (1, 2, 4), "unsupported lane count")
        queries = admitted = 0
        for item in insert.attempts():
            if item.key in INPUT_FX:
                item.check_input(insert.lanes)
            if item.canceled:
                item.check_cancellation(insert.lanes)
            if item.quota:
                need(insert.lanes == 4 and item.sequence > 0 and item.lane in range(4)
                     and not item.inserts and item.handle is None and item.charge is None
                     and not item.shared_uploads and not item.shared_releases,
                     "unexpected allocation refusal")
            need(expected in (NATIVE, COLD) and item.inserts in (0, 1)
                 and item.queries in ((2,) if item.inserts or item.quota else (0, 1))
                 and (item.inserts or not item.bound)
                 and item.edits >= 0 and item.polls >= 0
                 and (item.bound or not (item.edits or item.polls))
                 and (live or stopped or not item.queries), "unexpected insert phase")
            queries += item.queries
            admitted += item.inserts + int(item.quota)
        require(rf"^authorization: {queries} board queries \(0 failed\), "
                rf"{admitted} admitted, 0 refused$", host)
        cells = 2 * (2 + insert.lanes) if live or stopped else 0
        require(rf"^bus_coef_cache\s+{cells} of 448 cells, 0 replay\(s\)$", dsp)
        if live:
            for lane in range(insert.lanes):
                require(rf"^  strip {lane + 2}: Virtual {lane + 1} \(DSP input {24 + lane}\), "
                        rf"instance 0x{0x9d108 - lane * 38:x}, live ", dsp)
    require(rf"^plug-in host\s+plugin_host={int(insert is not None)}, active, epoch {3 if stopped else 2}$", host)
    require(r"^transactions: 0 held \(0 bytes\), 0 awaiting replies, 0 leaked$", host)
    require(r"^catalog: 5 module\(s\)$", host)
    require(r"^instances: 0$", host)
    require(
        rf"^input strips\s+on \(input_strips=1, mask 0x3, virtual 0x{virtual:x}, form sdk\), state "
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
        registers = (
            [("10000000" if i else "00000400")]
            + re.findall(r"[0-9a-f]{8}", GEOM)
            + [("0008000b" if i else "00081c0b")]
        )
        actual = re.findall(
            r"^  \+0x(?:000|010|014|018|01c|184|188|18c|190|194|198|19c|1a4) .*?0x([0-9a-f]{8})$",
            part,
            re.M,
        )
        need(actual == registers, "unexpected live DSP registers")
        transactions(block, i, live, stopped, insert)
        if insert is not None and live:
            used = re.findall(r"^  pool [0-3]: .* used (\d+) .* allocations (\d+) holds \2$", block, re.M)
            # Each retained Virtual strip adds two allocations in pool 1
            # (38 words) and four in pool 3 (1,024 words).
            n = insert.lanes
            retained = [("994", "5"), (str(168 + 38 * n), str(8 + 2 * n)),
                        ("32", "2"), (str(16416 + 1024 * n), str(10 + 4 * n))]
            need(used == (retained if i else [("0", "0")] * 4), "unexpected carrier allocation")
        if live:
            require(rf"^dsp {i}: .*rings allocated$", dsp)
            instance = ("9d1b0", "9d15c")[i] if insert is not None else "[0-9a-f]+"
            require(rf"^  strip {i}: input {i+1} \(DSP input {i}\), instance 0x{instance}, live ", dsp)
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


def idle_periods(text, *, pristine=False):
    """The privileged gates run only before or after a single duplex start."""
    rows = [line.split() for line in text.splitlines()]
    need(all(len(row) == 2 for row in rows), "malformed period counters")
    stats = dict(rows)
    need(len(stats) == len(rows), "duplicate period counters")
    generation = stats.get("transport_gen")
    need(generation in ("0", "1"), "invalid transport_gen")
    if pristine:
        need(generation == "0" and all(stats.get(name) == "0" for name in (
            "elapsed_hrtimer_rec", "elapsed_hrtimer_play", "elapsed_irq_rec", "elapsed_irq_play",
            "timer_irqs", "eob_irqs", "thread_runs", "settles",
        )), "earlier transport activity")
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


def panel_fields(text, name, pattern, count=1):
    # Count all rows for the field, including malformed duplicates.
    rows = re.findall(rf"^[ \t]*{name}\b.*$", text, re.M)
    matches = [re.fullmatch(name + r"[ \t]+" + pattern, row) for row in rows]
    need(len(rows) == count and all(matches), "invalid or ambiguous " + name)
    return matches


def preamp_fields(text):
    switches = panel_fields(text, "switches", r"([12]) pad [01] lowcut [01] phase [01] link ([01])", 2)
    inputs = panel_fields(text, "input", r"([12]) line [01] phantom [01] gain ([0-9]{1,2}) hiz1 ([01])", 2)
    for channel, (switch, source) in enumerate(zip(switches, inputs), 1):
        need(switch[1] == source[1] == str(channel), "ambiguous preamp")
        need(source[2] == "0" or 10 <= int(source[2]) <= 65, "invalid preamp gain")
    need(inputs[0][3] == inputs[1][3], "inconsistent Hi-Z")
    return switches, inputs


def input_source(text, index):
    match = re.findall(rf"^input {index + 1} line ([01]) ", text, re.M)
    return match[0] if len(match) == 1 else None


def input_edit_source(text, index, mode, previous):
    """Only a confirmed driver binding can move a live strip to a new source."""
    if previous not in ("0", "1") or not input_ready(text, index, loading=True, editing=True):
        return None
    source = input_source(text, index)
    if source == previous and "input_fx_source" not in text:
        return source  # Older drivers pin the source at LOAD.
    try:
        panel_fields(text, "relay_mode", "parked_pair")
        panel_fields(text, "input_fx_live_edit", "1")
        panel_fields(text, rf"input_fx[ \t]+{index + 1}", mode)
        panel_fields(text, rf"input_fx_source[ \t]+{index + 1}", "line" if source == "1" else "mic")
        if source != previous and not control_count(text):
            return None
    except RuntimeError:
        return None
    return source


def input_ready(text, index, *, loading, editing=False):
    """Cached preflight only. The driver must repeat the checks under lock."""
    need(index in (0, 1), "unsupported input")
    try:
        panel_fields(text, "readback", r"generation [1-9][0-9]*")
        route, = panel_fields(text, "direct", r"monitor (off|input1|input2|on)")
        if route[1] not in ("off", f"input{2 - index}"):
            if not (editing and loading):
                return False
            panel_fields(text, "input_fx_live_edit", "1")
        if not loading:
            return True
        switches, inputs = preamp_fields(text)
    except RuntimeError:
        return False
    return all(s[2] == "0" for s in switches) and (index == 1 or inputs[0][3] == "0")


def idle_panel(text, live, *, parked=False, live_insert=False):
    """Validate cached panel readings and idle sends, preserving physical settings."""

    need("invalid mixer readback" not in text and "no mixer readback" not in text, "bad readback")
    panel_fields(text, "readback", r"generation [1-9][0-9]*")
    panel_fields(text, "headphone_focus", "(?:monitor|headphone|unset)")
    panel_fields(text, "selected_input", "[01]")
    (alt,) = panel_fields(text, "altmon_select", "([0-3])")
    panel_fields(text, "direct", "monitor off" if live else "monitor unknown")
    (mon,) = panel_fields(text, r"monitor[ \t]+raw", r"([0-9]{1,3}) mute [01] dim [01] mono [01]")
    (hp,) = panel_fields(text, "headphone", r"raw ([0-9]{1,3}) talk [01]")
    need(max(int(mon[1]), int(hp[1])) <= 192, "invalid output level")
    panel_fields(text, "meter words", r"[0-9a-f]{8} [0-9a-f]{8}")
    _, inputs = preamp_fields(text)
    if live_insert:
        need(alt[1] == "0" and "talk 0" in hp[0] and all("phantom 0" in row[0] for row in inputs),
             "live insert setup requires ALT, talkback and phantom off")
    if parked:
        need("raw 0 mute 1 dim 0 mono 0" in mon[0] and "raw 0 talk 0" in hp[0]
             and all("phantom 0" in source[0] for source in inputs),
             "clock setup requires muted monitor at zero, headphones at zero and phantom off")
