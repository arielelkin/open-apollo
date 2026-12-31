# SPDX-License-Identifier: GPL-2.0-only
"""Emit private digest rows for one reviewed BX 20 Virtual 1/2 rehearsal.

Use an empty private output directory outside the source tree. Only a
diagnostic module built with -DUA_BX20_DIAGNOSTIC and -I pointing at
that directory consumes the include. The kernel pins the table separately.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct

STARTUP = "572d096be1e42004e14ae9bb92fbc69359fd9331089c858bfee034352d8672b9"
PAGES = 1145
READS = 22


def pins(raw):
    if sha256(raw).hexdigest() != STARTUP:
        raise ValueError("unapproved BX 20 Virtual 1/2 startup")
    calls = json.loads(raw)
    stage = calls[1:1 + PAGES + READS]
    if ([call[0] for call in stage] != ["write"] * PAGES + ["read"] * READS
            or calls[1 + len(stage)][0] != "start"):
        raise ValueError("wrong BX 20 staging sequence")
    return [sha256(struct.pack(f"<{len(words)}I", *words)).digest() for *_, words in stage]


def render(digests):
    return "".join("{" + ",".join(f"0x{byte:02x}" for byte in row) + "},\n" for row in digests)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("startup", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    digests = pins(args.startup.read_bytes())
    with (args.directory / "ua_bx20_pins.inc").open("x", encoding="ascii") as output:
        output.write(render(digests))
    print(sha256(b"".join(digests)).hexdigest())
