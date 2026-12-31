# SPDX-License-Identifier: GPL-2.0-only
"""Emit the private setter digest table for UA_PRECISION_DIAGNOSTIC.

Supply a plans directory populated by tools/build_precision.py for all
four titles and both widths, and an existing private include directory.
No device access. The kernel independently pins the complete digest table.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mixer-engine"))


def digest(render_id, first, stereo, body):
    words = (render_id, first, int(stereo), *body)
    return sha256(struct.pack(f"<{len(words)}I", *words)).digest()


def pins(plans):
    import desktop_classics
    import grid_stereo
    import grid_table
    from tools.compile_grid import sweep

    specs = json.loads((ROOT / "vst3/classics.json").read_bytes())
    rows = set()
    for key in (*grid_table.PRECISION, *grid_table.PRECISION_STEREO):
        stereo = key in grid_table.PRECISION_STEREO
        catalog = grid_stereo.for_key(key) if stereo else desktop_classics
        for index in ((0, 1) if stereo else (key,)):
            source = plans / key
            if stereo:
                source /= ("12", "34")[index]
            calls = catalog.startup(index, (source / "startup.json").read_bytes())
            table = catalog.load_table(index, calls, (source / "controls.bin").read_bytes())
            layout = table.layout
            groups = tuple(g.indices for g in layout.groups)
            for i, value in sweep(specs[key], groups):
                target = list(table.values)
                target[i] = value
                edit = table.plan(tuple(target))
                if edit is None:
                    continue
                rows.add(digest(layout.render_id, layout.first, stereo, edit.words[4:-4]))
                table.commit(edit, edit.after)
            if table.values != table.initial:
                raise ValueError("incomplete Precision sweep")
    return sorted(rows)


def render(rows):
    return "".join("{" + ",".join(f"0x{byte:02x}" for byte in row) + "},\n" for row in rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plans", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    rows = pins(args.plans)
    with (args.directory / "ua_precision_pins.inc").open("x", encoding="ascii") as output:
        output.write(render(rows))
    print(sha256(b"".join(rows)).hexdigest())
