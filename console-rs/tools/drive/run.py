#!/usr/bin/env python3
"""Drive uaconsole headless against the recording fake daemon and check what reached the
(fake) Apollo.

    tools/drive/run.py SCRIPT.txt [--uaconsole BIN] [--daemon-arg ARG]... [--catalogue]
                      [--native-slots] [--specs] [--pipewire-fixture] [--keep]
                      [--layout LAYOUT] [--device-index INDEX] [--panel-fixture | --front-panel]

`tools/drive/suite.sh [BIN [SCRIPT ...]]` uses each script's `#: ` flags.
Without SCRIPT it runs every script in scripts/.

SCRIPT is a `uaconsole --drive` script (crates/uaconsole/src/drive.rs). Lines starting with
`#! ` are assertions on the daemon log, run after the script:

    #! hw set_mixer_param 1 0 2 1          a hardware write (name then args; `*` matches any)
    #! tree /devices/0/inputs/0/Stereo/value true      a value the daemon published
    #! no hw set_driver_param 0 *          the opposite
    #! chain /devices/0/inputs/0/effects/0 0.6 0.7 UAD Test EQ    guarded add, edits and removal

With --native-edit PATH VALUE, seed the loaded synthetic insert with the CLI.
List every expected committed Gain/Echo pair in order, including the CLI edit:

    #! native 0.63 0.12

All writes must use the load ID from CLI inspection. Check CLI readback after
the seed and again after the views exit.

Exit 0 when the script ran and every assertion held. The daemon log is printed on failure.
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONSOLE_RS = HERE.parent.parent
FAKE = CONSOLE_RS.parent / "mixer-engine" / "tests" / "fake_hw_daemon.py"


def start_daemon(log, extra):
    p = subprocess.Popen([sys.executable, str(FAKE), "--log", str(log), *extra],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                         env={**os.environ, "HOME": str(log.parent / "home")})
    for line in p.stdout:
        if line.startswith("LISTENING "):
            return p, int(line.split()[1])
    raise SystemExit("fake daemon did not start")


def matches(pattern, entry):
    if pattern[0] == "hw":
        if "hw" not in entry or entry["hw"] != pattern[1]:
            return False
        args = [str(a) for a in entry["args"]]
        want = pattern[2:]
        return len(args) >= len(want) and all(w == "*" or w == a for w, a in zip(want, args))
    if pattern[0] == "tree":
        # the value may contain spaces: everything after the path
        return entry.get("tree") == pattern[1] and (len(pattern) < 3 or str(entry.get("value")) == " ".join(pattern[2:]))
    raise SystemExit(f"bad assertion {' '.join(pattern)}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("script", type=lambda p: Path(p).resolve())
    ap.add_argument("--uaconsole", default=os.environ.get("UACONSOLE", "uaconsole"))
    ap.add_argument("--layout", help="select a uaconsole layout")
    ap.add_argument("--console-peer", type=Path,
                    help="run a second drive script in the artwork layout on the same daemon")
    ap.add_argument("--device-index", type=int, help="select an engine device for the panel layout")
    ap.add_argument("--daemon-arg", action="append", default=[])
    ap.add_argument("--keep", action="store_true", help="keep the temp dir")
    ap.add_argument("--catalogue", action="store_true",
                    help="give the daemon the synthetic plug-in catalogue (fixtures/catalogue)")
    ap.add_argument("--native-slots", action="store_true",
                    help="the daemon also publishes native slot lists for that catalogue")
    ap.add_argument("--native-edit", nargs=2, metavar=("PATH", "VALUE"),
                    help="load the synthetic insert and edit it via the CLI before driving")
    panel = ap.add_mutually_exclusive_group()
    panel.add_argument("--panel-fixture", action="store_true",
                       help="drive the selected layout against a read-only Twin with --writes")
    panel.add_argument("--front-panel", action="store_true",
                       help="drive the dedicated --panel observer against a read-only Twin")
    ap.add_argument("--specs", action="store_true",
                    help="give uaconsole the synthetic panel specs (fixtures/specs), drawn as wireframes")
    ap.add_argument("--pipewire-fixture", action="store_true",
                    help="the daemon serves the synthetic pw-dump (mixer-engine/tests/fixtures) as PipeWire")
    ap.add_argument("--script-options", action="store_true",
                    help="include the options in the first #: directive")
    a = ap.parse_args()
    lines = a.script.read_text().splitlines()
    if a.script_options:
        options = next((line[3:] for line in lines if line.startswith("#: ")), "")
        a = ap.parse_args([*shlex.split(options), *sys.argv[1:]])
    checks = [l[3:].split() for l in lines if l.startswith("#! ")]
    native = [(float(c[1]), float(c[2])) for c in checks if c[0] == "native"]
    checks = [c for c in checks if c[0] != "native"]
    if bool(a.native_edit) != bool(native):
        ap.error("--native-edit and #! native assertions must be used together")
    if a.native_edit:
        a.daemon_arg.append("--loaded-native")
    if a.panel_fixture or a.front_panel:
        a.daemon_arg.append("--panel-fixture")
    if a.catalogue or a.native_slots:
        a.daemon_arg += ["--catalogue", str(HERE / "fixtures" / "catalogue")]
    if a.native_slots:
        a.daemon_arg += ["--native-slots"]
    if a.pipewire_fixture:
        a.daemon_arg += ["--pipewire-fixture", str(FAKE.parent / "fixtures" / "pipewire_dump.json")]

    tmp = Path(tempfile.mkdtemp(prefix="oa-drive-"))
    (tmp / "home").mkdir()
    log = tmp / "calls.jsonl"
    daemon, port = start_daemon(log, a.daemon_arg)
    # Plug-in window scales are saved under the config home: keep the user's out of it.
    env = {**os.environ, "XDG_CONFIG_HOME": str(tmp / "config")}
    if a.front_panel or a.layout == "panel":
        # A local import must never mask a missing built-in drawing or control.
        for key in ("OA_PLUGIN_ART", "OA_PLUGIN_SPECS", "UACONSOLE_PLUGIN_SPECS",
                    "OA_PLUGIN_WIREFRAME"):
            env.pop(key, None)
        env.update(HOME=str(tmp / "home"), XDG_DATA_HOME=str(tmp / "data"),
                   CONSOLE_RESOURCES=str(tmp / "no-resources"))
    elif a.panel_fixture:
        env["CONSOLE_RESOURCES"] = str(HERE / "fixtures" / "panel")
    if a.specs:
        env.update(OA_PLUGIN_SPECS=str(HERE / "fixtures" / "specs"), OA_PLUGIN_WIREFRAME="1")
    console = [a.uaconsole, "--drive", str(a.script), "--engine", f"127.0.0.1:{port}",
               "--panel" if a.front_panel else "--writes"]
    if a.layout is not None:
        console += ["--layout", a.layout]
    if a.device_index is not None:
        console += ["--device-index", str(a.device_index)]
    try:
        def drive(cmd, settings):
            return subprocess.run(cmd, cwd=a.script.parent, text=True, capture_output=True, env=settings)

        if a.native_edit:
            path, value = a.native_edit
            client = CONSOLE_RS.parent / "tools" / "oa-daemon-client.py"

            def cli(*args):
                cmd = [sys.executable, str(client), "--host", "127.0.0.1", "--port", str(port), *args]
                return json.loads(subprocess.check_output(cmd, env=env))

            load = cli("get", "--plugin", path)["PluginLoadId"]
            seed = cli("set", "--if-plugin", load, path, value)
        if a.console_peer:
            from concurrent.futures import ThreadPoolExecutor
            peer = [a.uaconsole, "--drive", str(a.console_peer), "--engine", f"127.0.0.1:{port}",
                    "--layout", "console", "--writes"]
            artwork = dict(env, CONSOLE_RESOURCES=str(HERE / "fixtures" / "panel"))
            with ThreadPoolExecutor(max_workers=1) as pool:
                other = pool.submit(drive, peer, artwork)
                runs = [drive(console, env), other.result()]
        else:
            runs = [drive(console, env)]
        for run in runs:
            sys.stdout.write(run.stdout)
            if run.returncode:
                sys.stderr.write(run.stderr)
        if any(run.returncode for run in runs):
            return 1
        time.sleep(0.5)
        if a.native_edit:
            final = cli("get", "--plugin", path)
    finally:
        daemon.terminate()
        daemon.wait()
    entries = [json.loads(l) for l in log.read_text().splitlines() if l.strip()]
    failed = []
    total = len(checks)
    if a.native_edit:
        total += 3  # ordered commits and two CLI readbacks
        edits = [e for e in entries if e.get("native") == "set"]
        if ([(e["actual"], e["echo"]) for e in edits] != native
                or any(not e["committed"] or e["if_plugin"] != load
                       or e["path"].removesuffix("/value") != path.removesuffix("/value") for e in edits)):
            failed.append(f"expected guarded commits for {path} on {load}: {native}")
        for snapshot, expected in ((seed, native[0][0]), (final, native[-1][0])):
            if snapshot["PluginLoadId"] != load or snapshot["NormalizedValue"] != expected:
                failed.append(f"expected CLI readback {expected} on {load}, got {snapshot}")
    for c in checks:
        if c[0] == "chain":
            _, slot, first, second, *title = c
            edits = [e for e in entries if e.get("native") == "set"]
            name = slot + "/EffectName/value"
            param = slot + "/parameters/0/NormalizedValue/value"
            expected = [(name, " ".join(title)), (param, float(first)), (param, float(second)), (name, "")]
            if ([(e["path"], e["actual"]) for e in edits] != expected
                    or not all(e["committed"] for e in edits)
                    or not (edits[0]["if_chain"] and edits[3]["if_chain"]
                            and edits[0]["if_chain"] != edits[3]["if_chain"])
                    or not (edits[1]["if_plugin"] and edits[1]["if_plugin"] == edits[2]["if_plugin"])
                    or any(edits[-1][k] for k in ("leases", "active", "allocated"))):
                failed.append(" ".join(c))
            continue
        negate = c[0] == "no"
        pat = c[1:] if negate else c
        hit = any(matches(pat, e) for e in entries)
        if hit == negate:
            failed.append(" ".join(c))
    for f in failed:
        print(f"FAIL {f}")
    if failed:
        print("--- daemon log")
        for e in entries:
            if "hw" in e or "native" in e or any(k in e.get("tree", "") for k in ("Stereo", "Link", "Active", "Name")):
                print(json.dumps(e))
    if not a.keep:
        subprocess.run(["rm", "-rf", str(tmp)])
    print(f"{total - len(failed)}/{total} assertions passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
