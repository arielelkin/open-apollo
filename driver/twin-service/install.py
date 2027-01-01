# SPDX-License-Identifier: GPL-2.0-only
"""Install the opt-in systemd socket from a trusted checkout. Never load a driver."""

import argparse
import hashlib
import os
from pathlib import Path
import pwd
import stat
import subprocess as sp
import sys

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parents[1] / "mixer-engine"
sys.path.insert(0, str(HERE))

from twin_service.profile import (
    FW, HOLD, INPUT_FX, MOD, MODULE, NEVE88, PAIRED, PHYSICAL_CLASSICS, PINS, PRECISION, PROTOCOL, ROOT, RULE, SOCKET,
    NEVE_METER_SPECS, input_profiles, need,
)
from twin_service.trusted import (
    check_conflicts, check_module, check_tools, clear_staging, locked, run, trusted,
)

UNIT = Path("/etc/systemd/system")
OTHER_UNIT_DIRS = (Path("/run/systemd/system"), Path("/usr/local/lib/systemd/system"),
                   Path("/usr/lib/systemd/system"), Path("/lib/systemd/system"))
NAME = "open-apollo-twin.socket"
UNITS = (NAME, "open-apollo-twin@.service")
CODE = ("__init__.py", "profile.py", "validation.py", "trusted.py", "worker.py")
SYSTEMCTL = "/usr/bin/systemctl"
PRECISION_DAW_MARKER = "desktop-precision-daw-v2"
LOAD_STATUS_MARKER = "desktop-load-status-v2"
AUTHORIZATIONS = ("idle-clock", "mic-gain", "preamp-edits", "preamp-relays", "manual-phantom",
                  "desktop-1176", "desktop-live",
                  "desktop-live-2", "desktop-live-4", "desktop-live-direct", "desktop-live-inputs",
                  "desktop-live-controls", "desktop-live-chains", "desktop-live-neve", "desktop-precision",
                  "desktop-neve-meters", PRECISION_DAW_MARKER, LOAD_STATUS_MARKER,
                  *("desktop-input-" + key for key in sorted(PHYSICAL_CLASSICS)))
HOST = ("desktop_1176.py", "hardware.py", "model_features.py", "plugin_driver.py",
        "plugin_license.py", "legacy_1176.py", "legacy_1176_table.py", "vst3_1176.py")
CHAIN_HOST = ("desktop_chain.py", "native_carrier.py")
CLASSIC_HOST = ("desktop_classics.py", "classic_table.py", "bx20_table.py", "eqp_table.py", "fet_table.py")


def read_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        need(stat.S_ISREG(os.fstat(fd).st_mode), f"expected regular file {path}")
        return src.read()


def unit_bytes(name, uid, insert=False):
    data = read_file(HERE / "systemd" / name).replace(b"@UID@", str(uid).encode("ascii"))
    if insert and name.endswith(".service"):
        # The isolated driver requires this capability for every host ioctl.
        # Ordinary desktop packages retain their original bounding set.
        data = data.replace(b" CAP_FOWNER\n", b" CAP_FOWNER CAP_SYS_ADMIN\n")
        need(b" CAP_SYS_ADMIN\n" in data, "missing plug-in host capability")
    return data


def insert_assets():
    # Import the checkout's code only. The optional asset directory contains
    # data, never Python modules or a custom search path.
    sys.path.insert(0, str(HERE.parents[1] / "mixer-engine"))
    try:
        from desktop_1176 import FILES
        return FILES
    finally:
        sys.path.pop(0)


def input_assets(key, folder):
    sys.path.insert(0, str(HERE.parents[1] / "mixer-engine"))
    try:
        from desktop_1176 import INPUT_CODES, input_files
        need(INPUT_FX == INPUT_CODES, "inconsistent input profiles")
        return input_files(key, read_file(folder / "startup.json"))
    finally:
        sys.path.pop(0)


def classic_path(value):
    """Allow explicit stereo KEY=PATH and the established named directories."""
    key, sep, folder = value.partition("=")
    if sep and key in PAIRED:
        path = Path(folder)
        if path.name != key:
            raise argparse.ArgumentTypeError(f"expected a directory named {key}")
        return path
    return Path(value)


def control_table(key):
    if key in PAIRED:
        return PAIRED[key].table
    if key in NEVE88:
        return "neve_table.py"
    # Keep one list of recipes in the host. A basic installation does
    # not need the additional plug-in runtime.
    sys.path.insert(0, str(ENGINE))
    try:
        from desktop_classics import GRID
        return "grid_table.py" if key in GRID else None
    finally:
        sys.path.pop(0)


def classic_assets(folder, *, pair=None):
    """Derive the exact file list only after identifying a pinned startup."""
    sys.path.insert(0, str(HERE.parents[1] / "mixer-engine"))
    try:
        import desktop_classics
        key = folder.name.removeprefix("classic-")
        if key in PAIRED and pair in (0, 1):
            from desktop_1176 import paired_profile
            return paired_profile(key).files(pair, read_file(folder / ("12", "34")[pair] / "startup.json"))
        need(key in desktop_classics.PROFILES, "unsupported insert profile")
        return desktop_classics.files(key, read_file(folder / "startup.json"))
    finally:
        sys.path.pop(0)


def precision_daw_eligible(markers):
    """Keep general diagnostic installations out of desktop discovery."""
    titles = {key for key in PRECISION if "desktop-" + key in markers}
    return (bool(titles) and titles <= {"pdelay", "pdelayl", "preflect"}
            and not any("desktop-input-" + key in markers for key in PRECISION))


def payload(uid, firmware, *, allow_idle_clock=False, allow_mic_gain=False,
            allow_preamp_edits=False, allow_preamp_relays=False, allow_manual_phantom=False,
            legacy1176=None, classics=(), live_inserts=False, live_lanes=1, live_direct=False,
            live_inputs=None, precision=False, neve_meter_specs=None):
    """Only these files can be installed. The admin trusts the checkout and its build."""
    selected = any(folder.name in PRECISION for folder in classics)
    need(selected is precision, "Precision profiles require --precision and a matching --classic")
    if precision:
        need(live_inserts and live_lanes == 4, "Precision requires --live-inserts --live-lanes 4")
    module = read_file(HERE.parent / MODULE.name)
    pin = hashlib.sha256(module).hexdigest().encode()
    files = {
        ROOT / "uid": (str(uid).encode("ascii"), 0o644),
        ROOT / "protocol": (PROTOCOL.encode("ascii"), 0o644),
        ROOT / "serve": (read_file(HERE / "serve"), 0o644),
        MODULE: (module, 0o600),
        ROOT / "ua_apollo.ko.sha256": (pin, 0o644),
    }
    if allow_idle_clock:
        files[ROOT / "idle-clock"] = (pin, 0o600)
    if allow_mic_gain:
        files[ROOT / "mic-gain"] = (pin, 0o600)
    if allow_preamp_edits:
        files[ROOT / "preamp-edits"] = (pin, 0o600)
    if allow_preamp_relays:
        files[ROOT / "preamp-relays"] = (pin, 0o600)
    if allow_manual_phantom:
        need(allow_preamp_relays and live_inputs is not None,
             "manual phantom requires --allow-preamp-relays and --live-inputs")
        files[ROOT / "manual-phantom"] = (pin, 0o600)
    need(live_lanes in (1, 2, 4) and (live_lanes == 1 or live_inserts),
         "multiple lanes require --live-inserts")
    if live_lanes > 1:
        files[ROOT / f"desktop-live-{live_lanes}"] = (pin, 0o600)
        if live_lanes == 4:
            files[ROOT / LOAD_STATUS_MARKER] = (pin, 0o600)
    if live_direct:
        need(live_inserts, "direct sends with inserts require --live-inserts")
        files[ROOT / "desktop-live-direct"] = (pin, 0o600)
    if live_inserts:
        need(legacy1176 is not None, "live inserts require --legacy1176")
        files[ROOT / "desktop-live"] = (pin, 0o600)
    if live_inputs is not None:
        need(live_direct and live_lanes == 4, "input inserts require --live-direct --live-lanes 4")
        for name in CHAIN_HOST:
            files[ROOT / name] = (read_file(HERE.parents[1] / "mixer-engine" / name), 0o644)
        need(not live_inputs.is_symlink(), "invalid input directory")
        # A DAW bundle alone doesn't grant a physical input route. Stage
        # only explicitly supplied pairs, including both MON and REC.
        virtual = {p.name for p in classics}
        physical = {k for k in PHYSICAL_CLASSICS
                    if any(os.path.lexists(live_inputs / f"{k}-{mode}") for mode in ("mon", "rec"))}
        need(physical <= virtual, "physical input profiles require matching --classic bundles")
        for key in input_profiles({"1176", *(NEVE88 & virtual), *physical}):
            folder = live_inputs / key.removeprefix("1176-")
            need(not folder.is_symlink() and folder.is_dir(), f"missing input profile {key}")
            assets = input_assets(key, folder)
            need({p.name for p in folder.iterdir()} == set(assets),
                 f"unexpected {key} files")
            for name, expected in assets.items():
                contents = read_file(folder / name)
                need(hashlib.sha256(contents).hexdigest() == expected, f"wrong {key} digest for {name}")
                files[ROOT / ("classic-" + key) / name] = (contents, 0o600)
    if classics or live_inserts:
        need(legacy1176 is not None, "additional inserts require --legacy1176")
        for name in CLASSIC_HOST:
            files[ROOT / name] = (read_file(HERE.parents[1] / "mixer-engine" / name), 0o644)
        for folder in classics:
            key = folder.name
            need(key not in INPUT_FX and not key.startswith("classic-")
                 and ROOT / ("desktop-" + key) not in files,
                 "use one directory named for each class")
            table = control_table(key)
            if key in PAIRED or table or key == "reve":
                need(live_inserts and live_lanes == 4, f"{key} requires --live-inserts --live-lanes 4")
            if table:
                files[ROOT / table] = (read_file(HERE.parents[1] / "mixer-engine" / table), 0o644)
            if key in PAIRED:
                need(not folder.is_symlink() and {p.name for p in folder.iterdir()} == {"12", "34"}
                     and all(not p.is_symlink() and p.is_dir() for p in folder.iterdir()),
                     f"expected both {key} pair directories")
                name = PAIRED[key].adapter
                files[ROOT / name] = (read_file(HERE.parents[1] / "mixer-engine" / name), 0o644)
                groups = [(leaf, classic_assets(folder, pair=i)) for i, leaf in enumerate(("12", "34"))]
                # Crash cleanup identifies the staged modules from pair 12.
                first, second = ({n: pin for n, pin in assets.items() if n.endswith(".bill")}
                                 for _, assets in groups)
                need(first == second and len(first) == PAIRED[key].modules, f"unexpected {key} pair modules")
            else:
                groups = [("", classic_assets(folder))]
            for leaf, assets in groups:
                for name, expected in assets.items():
                    contents = read_file(folder / leaf / name)
                    need(hashlib.sha256(contents).hexdigest() == expected, f"wrong {key} digest for {name}")
                    files[ROOT / ("classic-" + key) / leaf / name] = (contents, 0o600)
            files[ROOT / ("desktop-" + key)] = (pin, 0o600)
    if legacy1176 is not None:
        need(allow_preamp_relays, "1176 requires --allow-preamp-relays")
        files[ROOT / "desktop-1176"] = (pin, 0o600)
        name = "insert.py"
        files[ROOT / "twin_service" / name] = (read_file(HERE / "twin_service" / name), 0o644)
        for name in HOST:
            files[ROOT / name] = (read_file(HERE.parents[1] / "mixer-engine" / name), 0o644)
        for name, expected in insert_assets().items():
            contents = read_file(legacy1176 / name)
            need(hashlib.sha256(contents).hexdigest() == expected, f"wrong 1176 digest for {name}")
            files[ROOT / "legacy1176" / name] = (contents, 0o600)
    for name in CODE:
        files[ROOT / "twin_service" / name] = (read_file(HERE / "twin_service" / name), 0o644)
    for key, expected in PINS.items():
        name = key + ".bill"
        data = read_file(firmware / name)
        need(hashlib.sha256(data).hexdigest() == expected, f"wrong firmware digest for {name}")
        files[ROOT / "dsp" / name] = (data, 0o600)
    for name in UNITS:
        files[UNIT / name] = (unit_bytes(name, uid, legacy1176 is not None), 0o644)
    if live_inputs is not None:
        # Publish discovery only after the worker, driver and all bundles.
        for key in sorted(physical):
            files[ROOT / ("desktop-input-" + key)] = (pin, 0o600)
        if any(folder.name in NEVE88 for folder in classics):
            files[ROOT / "desktop-live-neve"] = (pin, 0o600)
        files[ROOT / "desktop-live-chains"] = (pin, 0o600)
        files[ROOT / "desktop-live-controls"] = (pin, 0o600)
        files[ROOT / "desktop-live-inputs"] = (pin, 0o600)
    if precision:
        files[ROOT / "desktop-precision"] = (pin, 0o600)
        # Discovery only. write_tree checks the copied module's mkii_precision=2
        # and four-lane grid support before writing this final marker.
        if precision_daw_eligible({path.name for path in files if path.parent == ROOT}):
            files[ROOT / PRECISION_DAW_MARKER] = (pin, 0o600)
    if neve_meter_specs is not None:
        need(ROOT / "neve_table.py" in files and not neve_meter_specs.is_symlink(),
             "meter diagnostics require Neve profiles and a local specs directory")
        for keys, name, expected in NEVE_METER_SPECS.values():
            if any(ROOT / ("desktop-" + k) in files for k in keys):
                data = read_file(neve_meter_specs / name)
                need(hashlib.sha256(data).hexdigest() == expected, f"wrong 88RS meter digest for {name}")
                files[ROOT / name] = (data, 0o600)
        files[ROOT / "desktop-neve-meters"] = (pin, 0o600)
    return files


def discard(created):
    """Check the entire set before deleting only the recorded entries."""
    for path, original in created.items():
        current = path.lstat()
        need(os.path.samestat(original, current), f"replaced file {path}")
        if stat.S_ISDIR(current.st_mode):
            need(all(p in created for p in path.iterdir()), f"unexpected files in {path}")
        else:
            need(stat.S_ISREG(current.st_mode) and current.st_nlink == 1, f"unsafe file {path}")
    for path in reversed(created):
        if stat.S_ISDIR(created[path].st_mode):
            path.rmdir()
        else:
            path.unlink()


def write_tree(uid, firmware, stage=None, *, allow_idle_clock=False, allow_mic_gain=False,
               allow_preamp_edits=False, allow_preamp_relays=False, allow_manual_phantom=False,
               legacy1176=None, classics=(), live_inserts=False, live_lanes=1, live_direct=False,
               live_inputs=None, precision=False, neve_meter_specs=None):
    """Build the same tree for offline staging and installation. Never overwrite."""
    files = payload(uid, firmware, allow_idle_clock=allow_idle_clock,
                    allow_mic_gain=allow_mic_gain, allow_preamp_edits=allow_preamp_edits,
                    allow_preamp_relays=allow_preamp_relays, allow_manual_phantom=allow_manual_phantom,
                    legacy1176=legacy1176, classics=classics, live_inserts=live_inserts, live_lanes=live_lanes,
                    live_direct=live_direct, live_inputs=live_inputs, precision=precision, neve_meter_specs=neve_meter_specs)

    def at(path):
        return path if stage is None else stage / path.relative_to("/")

    if stage is not None:
        stage.mkdir(mode=0o700)
        for directory in (ROOT.parent, UNIT):
            at(directory).mkdir(parents=True)
    else:
        trusted(UNIT, directory=True)
        trusted(ROOT.parent.parent, directory=True)
        if not ROOT.parent.exists():
            ROOT.parent.mkdir()
            ROOT.parent.chmod(0o755)
        trusted(ROOT.parent, directory=True)

    created = {}
    try:
        directories = [ROOT, ROOT / "twin_service", ROOT / "dsp"]
        if legacy1176 is not None:
            directories.append(ROOT / "legacy1176")
        if live_inputs is not None:
            directories.extend(ROOT / ("classic-" + key)
                               for key in INPUT_FX if ROOT / ("classic-" + key) / "startup.json" in files)
        directories.extend(ROOT / ("classic-" + folder.name) for folder in classics)
        paired = {key for key in PAIRED if ROOT / ("desktop-" + key) in files}
        for key in sorted(paired):
            directories.extend(ROOT / ("classic-" + key) / leaf for leaf in ("12", "34"))
        for directory in directories:
            dest = at(directory)
            dest.mkdir()
            created[dest] = dest.lstat()
            dest.chmod(0o755 if directory in (ROOT, ROOT / "twin_service") else 0o700)
        for path, (data, mode) in files.items():
            dest = at(path)
            with dest.open("xb") as output:
                created[dest] = os.fstat(output.fileno())
                output.write(data)
                os.fchmod(output.fileno(), mode)
            if path == MODULE:
                # Check the copied bytes, never execute a user-supplied program.
                check_module(dest, allow_mic_gain=allow_mic_gain,
                             allow_preamp_edits=allow_preamp_edits,
                             allow_preamp_relays=allow_preamp_relays, insert=legacy1176 is not None,
                             allow_manual_phantom=allow_manual_phantom,
                             classics=bool(classics), live_inserts=live_inserts,
                             live_lanes=live_lanes, live_direct=live_direct,
                             paired=paired, live_inputs=live_inputs is not None,
                             grid=ROOT / "grid_table.py" in files,
                             ampeg=ROOT / "desktop-ampeg" in files,
                             bx20_mono=ROOT / "desktop-bx20" in files,
                             reve=ROOT / "desktop-reve" in files,
                             input_reve=ROOT / "desktop-input-reve" in files,
                             precision=ROOT / "desktop-precision" in files,
                             neve_meters=ROOT / "desktop-neve-meters" in files,
                             input_classics=any(ROOT / ("desktop-input-" + k) in files for k in PHYSICAL_CLASSICS),
                             neve88=ROOT / "neve_table.py" in files)
            if stage is None:
                trusted(dest)
    except BaseException:
        discard(created)
        raise
    return created


def install(uid, firmware, *, allow_idle_clock=False, allow_mic_gain=False,
            allow_preamp_edits=False, allow_preamp_relays=False, allow_manual_phantom=False,
            legacy1176=None, classics=(), live_inserts=False, live_lanes=1, live_direct=False,
            live_inputs=None, precision=False, neve_meter_specs=None):
    check_tools()
    check_conflicts()
    trusted(FW.parent.resolve(strict=True), directory=True)
    for path in (ROOT, SOCKET, FW):
        need(not os.path.lexists(path), f"existing {path}")
    for base in (UNIT, *OTHER_UNIT_DIRS):
        for name in UNITS:
            for path in (base / name, base / (name + ".d"), base / "sockets.target.wants" / name):
                need(not os.path.lexists(path), f"existing systemd unit or override {path}")
    pwd.getpwuid(uid)
    created = write_tree(uid, firmware, allow_idle_clock=allow_idle_clock,
                         allow_mic_gain=allow_mic_gain, allow_preamp_edits=allow_preamp_edits,
                         allow_preamp_relays=allow_preamp_relays, allow_manual_phantom=allow_manual_phantom,
                         legacy1176=legacy1176, classics=classics, live_inserts=live_inserts, live_lanes=live_lanes,
                         live_direct=live_direct, live_inputs=live_inputs, precision=precision, neve_meter_specs=neve_meter_specs)
    try:
        run(SYSTEMCTL, "daemon-reload")
    except BaseException:
        installed_files(uid)
        discard(created)
        raise
    try:
        run(SYSTEMCTL, "enable", "--now", NAME)
    except BaseException:
        # enable --now can create the wants link before startup fails.
        # Keep the complete installation if we cannot confirm it stopped.
        disable_and_remove(uid, created)
        raise


def installed_files(uid):
    """Record this worker's directories first so they are removed last."""
    expected = {
        ROOT: {"uid", "protocol", "serve", MODULE.name, "ua_apollo.ko.sha256", "dsp", "twin_service"},
        ROOT / "twin_service": set(CODE),
        ROOT / "dsp": {key + ".bill" for key in PINS},
    }
    for name in AUTHORIZATIONS:
        if os.path.lexists(ROOT / name):
            expected[ROOT].add(name)
    insert = "desktop-1176" in expected[ROOT]
    if expected[ROOT] & {"desktop-live-2", "desktop-live-4", "desktop-live-direct"}:
        need("desktop-live" in expected[ROOT], "missing live installation")
    if "desktop-live" in expected[ROOT]:
        need(insert, "missing base insert installation")
        expected[ROOT].update(CLASSIC_HOST)
    if LOAD_STATUS_MARKER in expected[ROOT]:
        need("desktop-live-4" in expected[ROOT], "unexpected LOAD status marker")
    if "desktop-live-chains" in expected[ROOT]:
        expected[ROOT].update(CHAIN_HOST)
        need("desktop-live-controls" in expected[ROOT], "unexpected chains without controls")
    if "desktop-live-controls" in expected[ROOT]:
        need("desktop-live-inputs" in expected[ROOT], "unexpected files without live inputs")
    physical = {k for k in PHYSICAL_CLASSICS if "desktop-input-" + k in expected[ROOT]}
    if physical:
        need("desktop-live-chains" in expected[ROOT] and
             all((ROOT / ("classic-" + k)).is_dir() for k in physical), "missing physical title installation")
    if "manual-phantom" in expected[ROOT]:
        need("desktop-live-inputs" in expected[ROOT], "manual phantom without live inputs")
    if "desktop-live-inputs" in expected[ROOT]:
        need({"desktop-live-4", "desktop-live-direct", "preamp-relays"} <= expected[ROOT],
             "missing live input installation")
        titles = {"1176", *physical, *(key for key in NEVE88 if (ROOT / ("desktop-" + key)).is_file())}
        for key in input_profiles(titles):
            folder = ROOT / ("classic-" + key)
            trusted(folder, directory=True)
            expected[ROOT].add(folder.name)
            expected[folder] = set(input_assets(key, folder))
    if insert:
        expected[ROOT].update(HOST, ("legacy1176",))
        expected[ROOT / "twin_service"].add("insert.py")
        expected[ROOT / "legacy1176"] = set(insert_assets())
        trusted(ROOT, directory=True)
        for folder in ROOT.glob("classic-*"):
            trusted(folder, directory=True)
            key = folder.name.removeprefix("classic-")
            if key in INPUT_FX:
                continue
            expected[ROOT].update(CLASSIC_HOST, (folder.name, "desktop-" + key))
            table = control_table(key)
            if key in PAIRED or table or key == "reve":
                need("desktop-live-4" in expected[ROOT], f"missing {key} four-lane installation")
            if table:
                expected[ROOT].add(table)
            if key in PAIRED:
                expected[ROOT].add(PAIRED[key].adapter)
                expected[folder] = {"12", "34"}
                for pair, leaf in enumerate(("12", "34")):
                    trusted(folder / leaf, directory=True)
                    expected[folder / leaf] = set(classic_assets(folder, pair=pair))
            else:
                expected[folder] = set(classic_assets(folder))
    need(("desktop-precision" in expected[ROOT]) == any("desktop-" + k in expected[ROOT] for k in PRECISION),
         "incomplete Precision diagnostic installation")
    # Older diagnostic installs lack the discovery marker and remain removable.
    if PRECISION_DAW_MARKER in expected[ROOT]:
        need(precision_daw_eligible(expected[ROOT]), "unexpected Precision DAW discovery marker")
    if "desktop-neve-meters" in expected[ROOT]:
        need("neve_table.py" in expected[ROOT], "missing 88RS meter profiles")
        for keys, name, _ in NEVE_METER_SPECS.values():
            if any("desktop-" + k in expected[ROOT] for k in keys):
                expected[ROOT].add(name)
    if "desktop-live-neve" in expected[ROOT]:
        need("desktop-live-controls" in expected[ROOT] and
             any("desktop-" + k in expected[ROOT] for k in NEVE88), "unexpected Neve controls")
    files = {}
    for folder, entries in expected.items():
        trusted(folder, directory=True)
        files[folder] = folder.lstat()
        need({p.name for p in folder.iterdir()} == entries, f"unexpected files in {folder}")
    for folder, entries in {**expected, UNIT: UNITS}.items():
        for name in entries:
            path = folder / name
            if path in expected:
                continue
            trusted(path)
            files[path] = path.lstat()
            need(files[path].st_nlink == 1, f"unsafe file {path}")
    need((ROOT / "uid").read_text() == str(uid), "different service owner")
    for name in expected[ROOT]:
        if name in AUTHORIZATIONS or name.startswith("desktop-"):
            need((ROOT / name).read_bytes() == (ROOT / "ua_apollo.ko.sha256").read_bytes(),
                 f"changed {name} authorization")
    for name in UNITS:
        need((UNIT / name).read_bytes() == unit_bytes(name, uid, insert), f"modified unit {name}")
    return files


def disable_and_remove(uid, files):
    run(SYSTEMCTL, "disable", "--now", NAME)
    installed_files(uid)
    discard(files)
    # A failed reload still leaves the filesystem ready for a fresh install.
    run(SYSTEMCTL, "daemon-reload")


def remove(uid):
    files = installed_files(uid)
    clear_staging()
    disable_and_remove(uid, files)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--uid", type=int, required=True, help="numeric desktop user ID")
    parser.add_argument("--firmware-dir", type=Path, help="directory containing your five .bill files")
    parser.add_argument("--legacy1176", type=Path,
                        help="include your generated, licensed 1176LN Legacy desktop bundle")
    parser.add_argument("--live-inserts", action="store_true",
                        help="allow sequential Virtual 1 effects during a single desktop session")
    parser.add_argument("--live-direct", action="store_true",
                        help="allow physical input monitoring during live inserts")
    parser.add_argument("--live-inputs", type=Path, metavar="DIR",
                        help="load DIR/rec and DIR/mon for 1176LN and DIR/KEY-rec and DIR/KEY-mon "
                             "for each selected Neve 88RS edition and any additional input title")
    parser.add_argument("--live-lanes", type=int, choices=(1, 2, 4),
                        help="reserve this many Virtual channels with --live-inserts (default one)")
    parser.add_argument("--precision", action="store_true",
                        help="include explicitly selected isolated Precision diagnostic profiles")
    parser.add_argument("--neve-meter-specs", type=Path, metavar="DIR",
                        help="enable diagnostic 88RS DSP meter reads using pinned local panel specs")
    parser.add_argument("--classic", dest="classics", type=classic_path, action="append", default=[],
                        help="stage one additional insert for hardware validation (repeatable)")
    parser.add_argument("--allow-idle-clock", action="store_true",
                        help="allow one stopped 44.1 to 48 kHz change on a parked cold Twin")
    preamp = parser.add_mutually_exclusive_group()
    preamp.add_argument("--allow-mic-gain", action="store_true",
                        help="allow gain edits on inputs already set to MIC")
    preamp.add_argument("--allow-preamp-edits", action="store_true",
                        help="allow MIC gain, low cut and polarity edits and matched rear LINE linking")
    preamp.add_argument("--allow-preamp-relays", action="store_true",
                        help="allow preamp edits and guarded MIC/LINE source and MIC PAD switches")
    parser.add_argument("--allow-manual-phantom", action="store_true",
                        help="allow manual 48 V changes with --allow-preamp-relays and --live-inputs")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--stage", type=Path, help="build a private tree in a new directory without root")
    action.add_argument("--remove", action="store_true", help="remove this installation while idle")
    args = parser.parse_args()
    need(0 < args.uid < 2**32 - 1, "expected a non-root desktop UID")
    options = dict(allow_idle_clock=args.allow_idle_clock, allow_mic_gain=args.allow_mic_gain,
                   allow_preamp_edits=args.allow_preamp_edits, allow_preamp_relays=args.allow_preamp_relays,
                   allow_manual_phantom=args.allow_manual_phantom,
                   legacy1176=args.legacy1176, classics=args.classics, live_inserts=args.live_inserts,
                   live_direct=args.live_direct, live_inputs=args.live_inputs, precision=args.precision,
                   neve_meter_specs=args.neve_meter_specs)
    if args.remove and (any(options.values()) or args.live_lanes is not None):
        parser.error("authorization flags are installation options")
    if args.remove == bool(args.firmware_dir):
        parser.error("specify either --firmware-dir or --remove")
    options["live_lanes"] = args.live_lanes or 1
    os.umask(0o077)
    if args.stage:
        need(os.geteuid() != 0, "use --stage unprivileged")
        write_tree(args.uid, args.firmware_dir, args.stage.absolute(), **options)
        return
    need(os.geteuid() == 0, "installation and removal require root")
    with locked():
        for path in (MOD, HOLD, RULE):
            need(not os.path.lexists(path), f"driver in use or unresolved session at {path}")
        if args.remove:
            remove(args.uid)
        else:
            install(args.uid, args.firmware_dir, **options)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, RuntimeError, sp.CalledProcessError) as error:
        if isinstance(error, sp.CalledProcessError) and error.stderr:
            print(error.stderr.rstrip(), file=sys.stderr)
        sys.exit(f"Twin service operation failed. {error}")
