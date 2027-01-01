# SPDX-License-Identifier: GPL-2.0-only
"""Shared installation and worker checks. All privileged commands use fixed paths."""

from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess as sp

from .profile import FIXED, FW, HOLD, INSERT, LOCK, MOD, PAIRED, PINS, PRECISION, ROOT, RULE, need

STAGE_MARKER = ".open-apollo-twin"


def run(program, *args, timeout=None):
    return sp.run(
        [program, *args],
        stdin=sp.DEVNULL,
        capture_output=True,
        check=True,
        timeout=timeout,
        text=True,
        env={"PATH": "/usr/sbin:/usr/bin", "LANG": "C"},
    ).stdout


def digest(path):
    with path.open("rb") as src:
        sha = hashlib.sha256()
        for block in iter(lambda: src.read(65536), b""):
            sha.update(block)
    return sha.hexdigest()


def trusted(path, *, directory=False):
    """Reject symlinks, non-root ownership and writable parents."""
    for item in (path, *path.parents):
        st = item.lstat()
        kind = stat.S_ISDIR if directory or item != path else stat.S_ISREG
        need(kind(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022, f"unsafe {item}")


@contextmanager
def locked():
    trusted(LOCK.parent, directory=True)
    fd = os.open(LOCK, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        trusted(LOCK)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def clear_staging():
    """Under the exclusive lock, recognize a complete stage from this installation."""
    clear_bills(FW, ("dsp",), PINS)


def clear_bills(root, directories, pins):
    try:
        root.lstat()
    except FileNotFoundError:
        return
    for path in (MOD, HOLD, RULE):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        raise RuntimeError(f"unresolved session at {path}")

    # /lib itself may be a symlink. No staged directory may be one.
    folder = root.parent.resolve(strict=True) / root.name
    marker = folder / STAGE_MARKER
    tree = {folder: {marker}}
    leaf = folder
    for subdir in directories:
        tree[leaf].add(leaf / subdir)
        leaf = leaf / subdir
        tree[leaf] = set()
    entries = {leaf / (key + ".bill"): pin for key, pin in pins.items()}
    tree[leaf].update(entries)
    for path, expected in tree.items():
        trusted(path, directory=True)
        need(stat.S_IMODE(path.lstat().st_mode) == 0o700 and set(path.iterdir()) == expected,
             f"unrecognized firmware staging at {folder}")
    pin = ROOT / "ua_apollo.ko.sha256"
    trusted(pin)
    for path in (marker, *entries):
        trusted(path)
        st = path.lstat()
        need(st.st_nlink == 1 and stat.S_IMODE(st.st_mode) == 0o600, "unsafe staged file")
    owner = pin.read_bytes()
    need(re.fullmatch(b"[a-f0-9]{64}", owner) and marker.read_bytes() == owner,
         "unknown staging owner")
    need(all(digest(path) == digest_pin for path, digest_pin in entries.items()),
         "incomplete firmware staging")
    for path in entries:
        path.unlink()
    marker.unlink()
    for path in reversed(tree):
        path.rmdir()


def check_tools():
    for path in (
        "/usr/bin/getfacl", "/usr/bin/setfacl", "/usr/bin/udevadm", "/usr/bin/journalctl",
        "/usr/sbin/modinfo", "/usr/sbin/modprobe", "/usr/sbin/insmod", "/usr/sbin/rmmod",
    ):
        need(Path(path).is_file() and os.access(path, os.X_OK), f"missing tool {path}")


def check_module(path, *, allow_mic_gain=False, allow_preamp_edits=False, allow_preamp_relays=False,
                 allow_manual_phantom=False, insert=False, classics=False, live_inserts=False, live_lanes=1,
                 live_direct=False, paired=(), live_inputs=False, neve88=(), grid=False, input_classics=False,
                 ampeg=False, reve=False, input_reve=False, precision=False, bx20_mono=False, neve_meters=False):
    """Return dependencies and preamp settings, using None for unsupported options."""
    def info(field):
        return run("/usr/sbin/modinfo", "-F", field, path).strip()

    need(sum((allow_mic_gain, allow_preamp_edits, allow_preamp_relays)) <= 1,
         "conflicting preamp authorizations")
    need(info("name") == "ua_apollo", "unexpected driver")
    need(info("vermagic").partition(" ")[0] == os.uname().release, "kernel mismatch")
    # Older modules may silently ignore unknown options, including the slot restriction.
    names = {line.partition(":")[0] for line in info("parm").splitlines()}
    need(FIXED.keys() <= names and "mkii_test_bdf" in names, "missing driver parameters")
    need(not (allow_mic_gain or allow_preamp_relays) or "mkii_mic_gain" in names,
         "missing mkii_mic_gain parameter")
    need(not (allow_preamp_edits or allow_preamp_relays) or "mkii_preamp_edits" in names,
         "missing mkii_preamp_edits parameter")
    if allow_preamp_relays:
        need(info("mkii_relay_profile") == "1", "unsupported mkii_relay_profile")
    if insert:
        need(allow_preamp_relays and INSERT.keys() <= names and info("mkii_desktop_insert") == "1",
             "unsupported desktop insert driver")
    if live_inserts:
        need(insert and "mkii_live_insert" in names and info("mkii_live_insert") == "1",
             "unsupported live insert driver")
    if live_direct:
        need(live_inserts and "mkii_live_direct" in names and info("mkii_live_direct") == "1",
             "unsupported live direct driver")
    if live_lanes == 4:
        need(live_inserts and "mkii_live_lanes" in names and info("mkii_live_four") == "1",
             "unsupported four-lane insert driver")
    elif live_lanes != 1:
        need(live_inserts and live_lanes == 2 and info("mkii_live_lanes") == "2",
             "unsupported dual insert driver")
    # Four-lane EDQUOT recovery depends on the paired driver revision
    # even when the installed catalog contains only mono effects.
    if live_lanes == 4 or paired:
        need(live_lanes == 4 and info("mkii_bx20st") == "1",
             "four-lane inserts require a driver with mkii_bx20st=1")
    if any(key in PRECISION for key in paired):
        need(precision, "missing Precision diagnostic authorization")
    if precision:
        need(live_inserts and live_lanes == 4 and grid and info("mkii_precision") == "2",
             "Precision requires four live lanes, grids and mkii_precision=2")
    if input_reve:
        need(live_inputs and input_classics and reve and info("mkii_input_reve") == "1",
             "Rev E physical inputs require mkii_input_reve=1")
    if reve:
        need(live_lanes == 4 and info("mkii_reve") == "1",
             "Rev E requires four live lanes and mkii_reve=1")
    if bx20_mono:
        need(not info("mkii_bx20_cold"), "the BX 20 cold tank driver excludes mono")
    if "bx20st" in paired:
        need(info("mkii_bx20_cold") == "1", "BX 20 requires the cold tank driver")
        need(info("mkii_bx20_pan") == "1", "BX 20 requires linked pan support")
    if live_inputs:
        need(live_direct and live_lanes == 4 and "mkii_live_inputs" in names
             and info("mkii_live_inputs") == "1" and info("mkii_input_controls") == "1"
             and info("mkii_input_chains") == "1",
             "unsupported live input insert driver")
    if allow_manual_phantom:
        need(allow_preamp_relays and live_inputs and "mkii_manual_phantom" in names
             and info("mkii_manual_phantom") == "1", "unsupported manual phantom profile")
    for key in PAIRED:
        if key != "bx20st" and key not in PRECISION and key in paired:
            need(info("mkii_" + key) == "1", f"{key} requires a driver with mkii_{key}=1")
    if input_classics:
        need(live_inputs and info("mkii_input_classics") == "1",
             "additional physical input titles require mkii_input_classics=1")
    if grid:
        need(live_lanes == 4 and info("mkii_grid") == "1",
             "parameter grids require a four-lane driver with mkii_grid=1")
    if ampeg:
        need(grid and live_inserts and info("mkii_ampeg") == "1",
             "staged Ampeg requires a live grid driver with mkii_ampeg=1")
    if neve88:
        revision = info("mkii_neve88")
        need(live_lanes == 4 and revision in ("1", "2", "3"),
             "Neve 88RS requires a four-lane driver with mkii_neve88 support")
        need(revision == "3",
             "88RS controls require the full mono profile (mkii_neve88=3)")
    if neve_meters:
        need(neve88 and live_inserts and info("mkii_neve_meters") == "1",
             "88RS meter diagnostics require mkii_neve_meters=1")
    if classics or live_inserts:
        need(insert and "mkii_classic" in names, "missing additional Virtual 1 driver profiles")
    depends = info("depends")
    modules = depends.split(",") if depends else []
    for name in modules:
        need(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]*", name)
             and name.replace("-", "_") != "ua_apollo", "unexpected driver dependency")
    gain = allow_mic_gain if "mkii_mic_gain" in names else None
    edits = allow_preamp_edits if "mkii_preamp_edits" in names else None
    phantom = allow_manual_phantom if "mkii_manual_phantom" in names else None
    return modules, gain, edits, phantom


def check_conflicts():
    """Never layer this service over the generic PCI installation or legacy worker."""
    try:
        run("/usr/sbin/modinfo", "-n", "ua_apollo")
    except sp.CalledProcessError as exc:
        if exc.returncode != 1 or "Module ua_apollo not found" not in exc.stderr:
            raise
    else:
        raise RuntimeError("an auto-loadable ua_apollo is already installed")

    conflicts = [
        Path("/usr/lib/open-apollo-twin"),
        Path("/etc/modules-load.d/ua_apollo.conf"),
        Path("/etc/modprobe.d/open-apollo-plugin-hosting.conf"),
        FW.parent / "universal-audio",
    ]
    for base in ("/etc", "/run", "/usr/local/lib", "/usr/lib", "/lib"):
        rules = Path(base) / "udev/rules.d"
        conflicts += [rules / "70-ua-apollo-access.rules", rules / "91-ua-apollo.rules"]
        if rules != RULE.parent:
            conflicts.append(rules / RULE.name)
    # The kernel also searches version-specific and update directories first.
    updates = FW.parent / "updates"
    release = os.uname().release
    for folder in (updates, updates / release, FW.parent / release):
        conflicts += [folder / "universal-audio", folder / FW.name]
    for path in conflicts:
        need(not os.path.lexists(path), f"conflicting installation at {path}")
