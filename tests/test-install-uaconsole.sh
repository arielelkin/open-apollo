#!/usr/bin/env bash
# Offline user install with a fake release build and a disposable home.
set -euo pipefail

repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
cd "$tmp"
mkdir -p home bin target/release art/appearance
touch art/appearance/Appearance.json
for cmd in bash chmod dirname flock install mkdir mktemp mv rm sed python3; do
    ln -s "$(command -v "$cmd")" "bin/$cmd"
done
cat > bin/cargo <<'SH'
#!/bin/sh
[ "$1" = metadata ] || exit 1
printf '{"target_directory":"%s/target"}\n' "$PWD"
SH
printf '#!/bin/sh\nexit 99\n' > target/release/uaconsole
chmod +x bin/cargo target/release/uaconsole

run() {
    env -i PATH="$tmp/bin" HOME="$tmp/home" XDG_RUNTIME_DIR="$tmp/runtime" OA_NO_LOG=1 CONSOLE_RESOURCES="$tmp/art" \
        bash "$repo/scripts/install-uaconsole.sh" --no-build "$@" > "$tmp/log"
}

if (( EUID != 0 )); then
    run
    [[ -x home/.local/bin/oa-daemon-client && -x home/.local/bin/uaconsole ]]
    run --uninstall
    [[ ! -e home/.local/bin/oa-daemon-client ]]
fi

prefix="$tmp/user prefix"
cli="$prefix/bin/oa-daemon-client"
run --prefix "$prefix" --check
[[ ! -e "$prefix" ]]
run --prefix "$prefix"
[[ -x "$prefix/bin/uaconsole" && -x "$cli" ]]
grep -Fxq "Exec=\"$prefix/bin/uaconsole\" --writes" "$prefix/share/applications/uaconsole.desktop"

# Use the installed command outside the checkout. The relative path exercises
# the desktop import but fails validation before any socket or audio operation.
env -i PATH="$tmp/bin" HOME="$tmp/home" "$cli" panel --help > help
grep -q -- '--meters' help
rc=0
env -i PATH="$tmp/bin" HOME="$tmp/home" "$cli" desktop relative >error 2>&1 || rc=$?
[[ "$rc" = 2 ]]
grep -q 'use the private directory' error

# The standalone CLI gets its desktop decoder from inside the archive.
env -i PATH="$tmp/bin" HOME="$tmp/home" python3 -IB - "$cli" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import oa_desktop
import pipewire_dump
assert pipewire_dump.__file__.startswith(sys.argv[1] + "/")
assert oa_desktop.graph_objects is pipewire_dump.graph_objects
PY

run --prefix "$prefix"
grep -Fq 'oa-daemon-client --help' log
run --prefix "$prefix" --uninstall
[[ ! -e "$cli" && ! -e "$prefix/bin/uaconsole" ]]

# Stand in for a checkout with a prebuilt bridge, even on a clean CI runner.
mkdir -p fixture/{scripts,mixer-engine/audio}
ln -s "$repo"/{console-rs,tools,driver,devices} fixture/
ln -s "$repo"/scripts/{install-uaconsole,oa-log,oa-cli}.sh fixture/scripts/
ln -s "$repo"/mixer-engine/{*.py,device_maps} fixture/mixer-engine/
touch fixture/mixer-engine/local_only.py
repo="$tmp/fixture"
app="$prefix/share/applications/uaconsole.desktop"
audio="$prefix/lib/open-apollo/console"
if run --prefix "$prefix" --desktop-audio 2>error; then exit 1; fi
grep -q 'No built bridge' error
[[ ! -e "$app" && ! -e "$audio" ]]
cp target/release/uaconsole fixture/mixer-engine/audio/oa-pw-duplex
if run --prefix "$prefix" --pactl /bin/pactl 2>error; then exit 1; fi
grep -q 'require --desktop-audio' error
if run --prefix "$prefix" --desktop-audio --pactl '%f' 2>error; then exit 1; fi
grep -q 'Cannot quote' error
[[ ! -e "$app" && ! -e "$audio" ]]
run --prefix "$prefix" --desktop-audio --pipewire-prefix 'private PW' --pactl="$tmp/custom pactl"
grep -Fxq "Exec=python3 -BEs \"$audio/tools/oa_console.py\" --console \"$prefix/bin/uaconsole\" --pipewire-prefix \"$tmp/private PW\" --pactl \"$tmp/custom pactl\"" "$app"
[[ -x "$cli" && -x "$audio/mixer-engine/audio/oa-pw-duplex" ]]
[[ ! -e "$audio/mixer-engine/local_only.py" ]]
[[ ! -e "$audio/driver/twin-service/twin_service/worker.py" ]]
[[ -z "$(find "$audio" \( -name 'test_*' -o -name '*.bill' -o -name '*.ko' -o -type l \) -print)" ]]
[[ "$(find "$prefix/share/applications" -name '*.desktop' -print)" == "$app" ]]
if command -v desktop-file-validate >/dev/null; then desktop-file-validate "$app"; fi

# While the owner holds its lock, all three paths must leave the live
# files in place. Check inodes too, since the bridge verifies its executable.
mkdir -p runtime/open-apollo
(
    exec 8>>runtime/open-apollo/desktop.lock
    flock -n 8
    files=("$app" "$cli" "$prefix/bin/uaconsole" "$audio/mixer-engine/audio/oa-pw-duplex")
    before="$(stat -c '%i %n' "${files[@]}")"
    for action in --desktop-audio "" --uninstall; do
        if run --prefix "$prefix" ${action:+"$action"} 2>error; then exit 1; fi
        grep -q 'Finish disconnecting' error
        [[ "$(stat -c '%i %n' "${files[@]}")" == "$before" ]]
    done
)

# Exercise the installed entry point and map generator without hardware,
# desktop services, sockets, a GUI, PYTHONPATH, or access to the source tree.
env -i HOME="$tmp/home" PATH="$tmp/bin" python3 -IB - "$app" <<'PY'
import json
from pathlib import Path
import shlex
import sys
from types import SimpleNamespace
from unittest.mock import patch

entry = Path(sys.argv[1]).read_text().splitlines()
command, = (line[5:] for line in entry if line.startswith("Exec="))
_, _, script, *args = shlex.split(command)
sys.path.insert(0, str(Path(script).parent))
import oa_console
import oa_console_twin
import oa_desktop
import pipewire_state
import ua_mixer_daemon

assert oa_desktop.graph_objects is pipewire_state.graph_objects

with patch.dict(sys.modules, {"gi.repository": SimpleNamespace(Gio=None, GLib=None)}), \
     patch.object(oa_console_twin, "check_tools") as tools, \
     patch.object(oa_console_twin, "check_runtime") as runtime, \
     patch.object(oa_console_twin, "discover", side_effect=AssertionError), \
     patch.object(oa_console.sp, "run") as pact:
    oa_console.main([*args, "--check"])
    tools.assert_called_once()
    runtime.assert_called_once_with(Path(args[args.index("--pipewire-prefix") + 1]))
    assert pact.call_args.args[0] == [args[args.index("--pactl") + 1], "--format=json", "--version"]

source = SimpleNamespace(model="apollo-twin-mkii")
with patch.object(ua_mixer_daemon, "HardwareBackend", side_effect=AssertionError):
    observer = ua_mixer_daemon.PanelObserver(source, 0, Path.home())
    assert observer.profile.model == source.model
with patch.object(oa_console_twin, "discover", return_value=None), \
     patch.object(oa_console, "runtime_directory", return_value=Path.home()), \
     patch.object(oa_console.Window, "read", side_effect=EOFError), \
     patch.object(oa_console.sp, "Popen") as launch:
    oa_console.main(args)
    launch.assert_called_once()
    assert "--desktop-session" in launch.call_args.args[0]
    sent = launch.return_value.__enter__.return_value.stdin.write.call_args.args[0]
    assert json.loads(sent)["phase"] == "absent"
PY

# A reinstall without options restores the ordinary menu entry. Only the
# installer-owned runtime is removed, even in a shared prefix.
touch "$prefix/lib/open-apollo/unrelated"
run --prefix "$prefix" --desktop-audio
grep -Fxq "Exec=python3 -BEs \"$audio/tools/oa_console.py\" --console \"$prefix/bin/uaconsole\"" "$app"
run --prefix "$prefix"
grep -Fxq "Exec=\"$prefix/bin/uaconsole\" --writes" "$app"
[[ ! -e "$audio" && -e "$prefix/lib/open-apollo/unrelated" ]]
run --prefix "$prefix" --desktop-audio
run --prefix "$prefix" --uninstall
[[ ! -e "$audio" && ! -e "$app" && -e "$prefix/lib/open-apollo/unrelated" ]]
mkdir "$audio"
touch "$audio/personal"
if run --prefix "$prefix" --desktop-audio 2>error; then exit 1; fi
run --prefix "$prefix" --uninstall
[[ -f "$audio/personal" ]]

# Never overwrite or remove a personal command, even a dangling symlink.
printf 'personal\n' > "$cli"
run --prefix "$prefix"
run --prefix "$prefix" --uninstall
grep -Fxq personal "$cli"
ln -sf missing "$cli"
run --prefix "$prefix"
run --prefix "$prefix" --uninstall
[[ "$(readlink "$cli")" = missing ]]

rm bin/python3 "$cli"
printf '#!/bin/sh\nexit 1\n' > bin/python3
chmod +x bin/python3
run --prefix "$prefix"
grep -q 'Skipping oa-daemon-client' log
[[ -x "$prefix/bin/uaconsole" && ! -e "$cli" ]]
rm bin/python3
run --prefix "$prefix"
grep -q 'Skipping oa-daemon-client' log
[[ -x "$prefix/bin/uaconsole" && ! -e "$cli" ]]
echo 'All user console installer checks passed.'
