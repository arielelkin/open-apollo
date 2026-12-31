#!/usr/bin/env bash
# Offline user install with a fake release build and a disposable home.
set -euo pipefail

repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
cd "$tmp"
mkdir -p home bin target/release art/appearance
touch art/appearance/Appearance.json
for cmd in bash chmod cp diff dirname flock install mkdir mktemp mv realpath rm sed python3; do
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
if "$cli" session --check 2>error; then exit 1; fi
grep -q 'install Console with --desktop-audio' error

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
ln -s "$repo"/{console-rs,tools,driver,devices,vst3} fixture/
ln -s "$repo"/scripts/{oa-log,oa-cli}.sh fixture/scripts/
# Default-prefix installs must ignore any real system service markers.
# Only the disposable installer sees a test root when PREFIX is empty.
sed 's|^SERVICE_ROOT="\${PREFIX}/|SERVICE_ROOT="${PREFIX:-$HOME}/|' \
    "$repo/scripts/install-uaconsole.sh" > fixture/scripts/install-uaconsole.sh
grep -Fq 'SERVICE_ROOT="${PREFIX:-$HOME}/' fixture/scripts/install-uaconsole.sh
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

# Test exec of the packaged CLI from outside the checkout. The fake owner
# proves both desktop paths survive spaces and no display is required.
(
    cd "$audio/tools"
    mv oa_console.py oa_console.real
    trap 'mv -f oa_console.real oa_console.py' EXIT
    printf 'import sys\nprint(*sys.argv[1:], sep="\\n")\n' > oa_console.py
    env -i HOME="$tmp/home" PATH="$tmp/bin" "$cli" session --check > "$tmp/cli-args"
    diff -u <(printf '%s\n' --headless --pipewire-prefix "$tmp/private PW" --pactl "$tmp/custom pactl" --check) "$tmp/cli-args"
    env -i HOME="$tmp/home" PATH="$tmp/bin" "$cli" session --daw > "$tmp/cli-args"
    grep -Fxq -- '--daw=list' "$tmp/cli-args"
    env -i HOME="$tmp/home" PATH="$tmp/bin" "$cli" session --daw off > "$tmp/cli-args"
    grep -Fxq -- '--daw=off' "$tmp/cli-args"
)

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

# The companion and DAW bundle come from the same CMake build and configuration.
build="$tmp/build directory"
helper="$build/bin/Release/oa-1176-desktop"
source_bundle="$build/VST3/Release/OpenApollo1176.vst3"
resources="$source_bundle/Contents/Resources"
module="$source_bundle/Contents/x86_64-linux/OpenApollo1176.so"
vst3_dir="$prefix/.vst3"
vst3="$vst3_dir/OpenApollo1176.vst3"
companion="$audio/mixer-engine/audio/oa-1176-desktop"
legacy=(--desktop-audio --legacy1176 "$helper")
mkdir -p "${helper%/*}"
cp target/release/uaconsole "$helper"
if run --prefix "$prefix" "${legacy[@]}" 2>error; then exit 1; fi
grep -Fq "No complete OpenApollo1176 VST3 bundle at $source_bundle" error
[[ ! -e "$companion" && ! -e "$vst3_dir" ]]
mkdir -p "$resources" "${module%/*}"
printf 'fake native module\n' > "$module"
printf '{}\n' > "$resources/moduleinfo.json"
if run --prefix "$prefix" "${legacy[@]}" 2>error; then exit 1; fi
grep -q 'No complete OpenApollo1176 VST3 bundle' error
[[ ! -e "$vst3_dir" ]]
printf 'SDK notice\n' > "$resources/VST3-SDK-LICENSE.txt"
printf 'additional resource\n' > "$resources/extra"
mkdir -p "$vst3_dir/Unrelated.vst3"
touch "$vst3_dir/Unrelated.vst3/personal"

# A different bundle or a symlink at the same path belongs to the user.
cp -a "$source_bundle" "$vst3"
printf 'personal\n' > "$vst3/Contents/Resources/extra"
if run --prefix "$prefix" "${legacy[@]}" 2>error; then exit 1; fi
grep -q 'Keeping existing' error
[[ ! -e "$companion" ]]
run --prefix "$prefix" --uninstall
grep -Fxq personal "$vst3/Contents/Resources/extra"
rm -rf -- "$vst3"
ln -s missing "$vst3"
if run --prefix "$prefix" "${legacy[@]}" 2>error; then exit 1; fi
grep -q 'Keeping existing' error
run --prefix "$prefix" --uninstall
[[ "$(readlink "$vst3")" == missing ]]
rm -- "$vst3"

# A failed first install must not introduce an auto-starting helper.
mv bin/mv bin/real-mv
cat > bin/failing-mv <<'SH'
#!/bin/sh
for arg do
    case "$arg" in
        */.openapollo-1176.*/new) exit 1 ;;
    esac
done
exec "${0%/*}/real-mv" "$@"
SH
chmod +x bin/failing-mv
ln -s failing-mv bin/mv
if run --prefix "$prefix" "${legacy[@]}" 2>error; then exit 1; fi
grep -q 'Could not install' error
[[ ! -e "$vst3" && ! -e "$companion" ]]
ln -sf real-mv bin/mv
run --prefix "$prefix" "${legacy[@]}"
grep -Fq 'native 48 kHz' log
grep -Fq "$vst3_dir in your DAW" log
[[ -x "$companion" && ! -e home/.vst3 ]]
diff -qr --exclude=.installed-by-uaconsole -- "$source_bundle" "$vst3"
run --prefix "$prefix" --uninstall
[[ ! -e "$vst3" && -e "$vst3_dir/Unrelated.vst3/personal" ]]

# Adopt an identical manual copy in place, then replace the entire bundle on upgrade.
cp -a "$source_bundle" "$vst3"
before="$(stat -c '%i' "$vst3")"
run --prefix "$prefix" "${legacy[@]}"
[[ "$(stat -c '%i' "$vst3")" == "$before" && -x "$companion" ]]
printf 'updated native module\n' > "$module"
rm -- "$resources/extra"
ln -sf failing-mv bin/mv
if run --prefix "$prefix" "${legacy[@]}" 2>error; then exit 1; fi
grep -q 'Could not install' error
[[ "$(stat -c '%i' "$vst3")" == "$before" && -f "$vst3/Contents/Resources/extra" ]]
[[ -z "$(find "$vst3_dir" -maxdepth 1 -name '.openapollo-1176.*' -print)" ]]
ln -sf real-mv bin/mv
run --prefix "$prefix" "${legacy[@]}"
diff -qr --exclude=.installed-by-uaconsole -- "$source_bundle" "$vst3"
run --prefix "$prefix" --desktop-audio
[[ ! -e "$vst3" && ! -e "$companion" && -e "$vst3_dir/Unrelated.vst3/personal" ]]

if (( EUID != 0 )); then
    run "${legacy[@]}"
    diff -qr --exclude=.installed-by-uaconsole -- "$source_bundle" "home/.vst3/OpenApollo1176.vst3"
    run --uninstall
    [[ ! -e home/.vst3/OpenApollo1176.vst3 ]]
fi

# Candidate builds alone never opt in. A staged service marker selects
# its matching helper and bundle only, preserving unmanaged user files.
marker="$prefix/usr/lib/open-apollo/twin-service/desktop-gray"
extra="$vst3_dir/OpenApolloGRAY.vst3"
extra_helper="$audio/mixer-engine/audio/oa-gray-desktop"
extra_source="${source_bundle%/*}/OpenApolloGRAY.vst3"
mkdir -p "${marker%/*}"
cp -a -- "$source_bundle" "$extra_source"
mv "$extra_source/Contents/x86_64-linux/"{OpenApollo1176,OpenApolloGRAY}.so
cp "$helper" "${helper%/*}/oa-gray-desktop"
run --prefix "$prefix" "${legacy[@]}"
[[ ! -e "$extra" && ! -e "$extra_helper" ]]
grep -Fq "No service marker at $marker" log
touch "$marker"
mkdir "$extra"
touch "$extra/personal"
if run --prefix "$prefix" "${legacy[@]}" 2>error; then exit 1; fi
grep -Fq "Keeping existing $extra" error
[[ -e "$extra/personal" && ! -e "$extra_helper" ]]
rm -r -- "$extra"
run --prefix "$prefix" "${legacy[@]}"
[[ -x "$extra_helper" && -f "$audio/vst3/classics.json" && -f "$vst3/Contents/.installed-by-uaconsole" ]]
diff -qr --exclude=.installed-by-uaconsole -- "$extra_source" "$extra"
env -i HOME="$tmp/home" PATH="$tmp/bin" python3 -BEs - "$audio" "$prefix" <<'CHECK'
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1] + "/tools")
import oa_console_twin as twin
twin.profile.ROOT = Path(sys.argv[2]) / "usr/lib/open-apollo/twin-service"
assert twin.insert_options() == ("off", ["off", "gray"])
twin.save_insert("gray")
assert twin.insert_options() == ("gray", ["off", "gray"])
assert twin.insert_bridge("gray").name == "oa-gray-desktop"
CHECK
# A failed second copy, second rename or final helper swap must leave
# both old modules and their matching audio tree intact.
old=("$vst3" "$extra" "$companion" "$extra_helper")
before="$(stat -c '%i %s' "${old[@]}")"
printf 'new release\n' > "$module"
printf 'new classic\n' > "$extra_source/Contents/x86_64-linux/OpenApolloGRAY.so"
mv bin/cp bin/real-cp
for step in copy classic helper; do
    cmd=mv
    case "$step" in
        copy) cmd=cp; pattern='*/OpenApolloGRAY.vst3/.' ;;
        classic) pattern='*/.openapollo-GRAY.*/new' ;;
        helper) pattern='*/.console.*/new' ;;
    esac
    cat > bin/fail-step <<SH
#!/bin/sh
for arg do
    case "\$arg" in
        $pattern) echo "failure at $step" >&2; exit 1 ;;
    esac
done
exec "\${0%/*}/real-$cmd" "\$@"
SH
    chmod +x bin/fail-step
    ln -sf fail-step "bin/$cmd"
    if run --prefix "$prefix" "${legacy[@]}" 2>error; then exit 1; fi
    grep -Fq "failure at $step" error
    ln -sf "real-$cmd" "bin/$cmd"
    [[ "$(stat -c '%i %s' "${old[@]}")" == "$before" ]]
    [[ -z "$(find "$vst3_dir" -maxdepth 1 -name '.openapollo-*' -print)" ]]
done
run --prefix "$prefix" "${legacy[@]}"
diff -qr --exclude=.installed-by-uaconsole -- "$source_bundle" "$vst3"
diff -qr --exclude=.installed-by-uaconsole -- "$extra_source" "$extra"
# A live service runs one PCM worker for all matching bundles. A missing
# helper must fail before replacing the previous working application.
live_marker="${marker%/*}/desktop-live"
dual_marker="${marker%/*}/desktop-live-2"
four_marker="${marker%/*}/desktop-live-4"
direct_marker="${marker%/*}/desktop-live-direct"
ln_marker="${marker%/*}/desktop-1176"
bx_marker="${marker%/*}/desktop-bx20"
bx_stereo_marker="${marker%/*}/desktop-bx20st"
eqp_stereo_marker="${marker%/*}/desktop-eqpst"
gray_stereo_marker="${marker%/*}/desktop-grayst"
rev_marker="${marker%/*}/desktop-reve"
live_worker="$audio/mixer-engine/audio/oa-live-desktop"
bx_source="${source_bundle%/*}/OpenApolloBX20.vst3"
bx_bundle="$vst3_dir/OpenApolloBX20.vst3"
bx_stereo_source="${source_bundle%/*}/OpenApolloBX20ST.vst3"
bx_stereo_bundle="$vst3_dir/OpenApolloBX20ST.vst3"
eqp_stereo_source="${source_bundle%/*}/OpenApolloEQPST.vst3"
eqp_stereo_bundle="$vst3_dir/OpenApolloEQPST.vst3"
gray_stereo_bundle="$vst3_dir/OpenApolloGRAYST.vst3"
rev_bundle="$vst3_dir/OpenApolloREVE.vst3"
amp_marker="${marker%/*}/desktop-ampeg"
amp_bundle="$vst3_dir/OpenApolloAMPEG.vst3"
for key in BX20 BX20ST EQPST GRAYST REVE AMPEG; do
    built="${source_bundle%/*}/OpenApollo$key.vst3"
    cp -a -- "$source_bundle" "$built"
    mv "$built/Contents/x86_64-linux/"{OpenApollo1176,"OpenApollo$key"}.so
done
# Stray live markers do not enable paired inserts or live direct monitoring in a fixed install.
touch "$bx_marker" "$rev_marker" "$bx_stereo_marker" "$eqp_stereo_marker" "$four_marker" "$direct_marker"
for key in bx20 reve bx20st eqpst; do cp "$helper" "${helper%/*}/oa-$key-desktop"; done
run --prefix "$prefix" "${legacy[@]}"
[[ ! -e "$bx_bundle" && ! -e "$rev_bundle" && ! -e "$audio/mixer-engine/audio/oa-bx20-desktop" ]]
[[ ! -e "$bx_stereo_bundle" && ! -e "$audio/mixer-engine/audio/oa-bx20st-desktop" ]]
[[ ! -e "$eqp_stereo_bundle" && ! -e "$audio/mixer-engine/audio/oa-eqpst-desktop" ]]
grep -Fq 'for direct input monitoring or to recover ordinary audio after a failed start.' log
if grep -Fq 'use Input monitoring on the desired physical input' log; then exit 1; fi
rm "$four_marker" "$direct_marker" "${helper%/*}/oa-"{bx20st,eqpst}-desktop
touch "$live_marker" "$ln_marker"
if run --prefix "$prefix" "${legacy[@]}" 2>error; then exit 1; fi
grep -q 'oa-live-desktop' error
[[ -x "$companion" && -x "$extra_helper" && ! -e "$live_worker" ]]
# Legacy desktop.cpp rejects the one-argument query with exit 2.
cat > "${helper%/*}/oa-live-desktop" <<'SH'
#!/bin/sh
[ "$#" = 1 ] && [ "$1" = --list-titles ] || exit 99
exit 2
SH
chmod +x "${helper%/*}/oa-live-desktop"
rm "${helper%/*}/oa-gray-desktop"
live=(--desktop-audio --legacy1176 "${helper%/*}/oa-live-desktop")
# A previous managed installation can still have produced these bundles.
cp -a -- "$bx_source" "$bx_bundle"
cp -a -- "$bx_stereo_source" "$bx_stereo_bundle"
touch "$bx_bundle/Contents/.installed-by-uaconsole" "$bx_stereo_bundle/Contents/.installed-by-uaconsole"
run --prefix "$prefix" "${live[@]}"
grep -Fq 'older oa-live-desktop cannot list titles' log
grep -Fq 'One mono insert can use the Twin at a time.' log
[[ -x "$live_worker" && ! -e "$companion" && ! -e "$extra_helper" ]]
[[ ! -e "$bx_bundle" && ! -e "$bx_stereo_bundle" && ! -e "$rev_bundle" ]]
[[ ! -e "$eqp_stereo_bundle" ]]
env -i HOME="$tmp/home" PATH="$tmp/bin" python3 -BEs - "$audio" "$prefix" <<'CHECK'
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1] + "/tools")
import oa_console_twin as twin
twin.profile.ROOT = Path(sys.argv[2]) / "usr/lib/open-apollo/twin-service"
assert twin.insert_options() == ("live", ["off", "1176", "gray", "live"])
twin.save_insert("off")
assert twin.insert_options()[0] == "off"
CHECK

# Two lanes keep the eligible mono titles.
touch "$dual_marker" "$amp_marker" "$gray_stereo_marker"
run --prefix "$prefix" "${live[@]}"
[[ ! -e "$amp_bundle" ]]
rm "$amp_marker"
grep -Fq 'Choose up to two simultaneous mono inserts in your DAW.' log
grep -Fq "For diagnostics, write off to $tmp/home/.config/open-apollo/desktop-1176" log
if grep -Fq 'Switch it off while disconnected' log; then exit 1; fi
if grep -Fq 'use Input monitoring on the desired physical input' log; then exit 1; fi
[[ -x "$live_worker" && -d "$vst3" && -d "$extra" && ! -e "$bx_bundle" && ! -e "$rev_bundle" ]]
[[ ! -e "$bx_stereo_bundle" && -f "$dual_marker" && -f "$bx_marker" && -f "$bx_stereo_marker" && -f "$rev_marker" ]]
[[ ! -e "$eqp_stereo_bundle" && -f "$eqp_stereo_marker" && ! -e "$gray_stereo_bundle" ]]
env -i HOME="$tmp/home" PATH="$tmp/bin" python3 -BEs - "$audio" "$prefix" <<'CHECK'
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1] + "/tools")
import oa_console_twin as twin
twin.profile.ROOT = Path(sys.argv[2]) / "usr/lib/open-apollo/twin-service"
assert twin.insert_options() == ("off", ["off", "1176", "gray", "live"])
CHECK

rm "$dual_marker"
touch "$four_marker"
rm "$bx_stereo_marker" "$eqp_stereo_marker" "$gray_stereo_marker"
run --prefix "$prefix" "${live[@]}"
grep -Fq 'Four Virtual channels reserved.' log
[[ -x "$live_worker" && -d "$vst3" && -d "$extra" && ! -e "$bx_bundle" && ! -e "$rev_bundle" ]]
[[ ! -e "$bx_stereo_bundle" && ! -e "$eqp_stereo_bundle" ]]
touch "$bx_stereo_marker" "$direct_marker" "${direct_marker%/*}/desktop-live-inputs"
mkdir -p "$tmp/home/.config/open-apollo"
printf 'off\r\n' > "$tmp/home/.config/open-apollo/desktop-1176"
run --prefix "$prefix" "${live[@]}"
grep -Fq 'With a matching driver and live inserts enabled, use Input monitoring on the desired physical input.' log
grep -Fq 'Keep DAW software monitoring off for that input.' log
grep -Fq 'UAD REC prints effects. UAD MON records dry.' log
grep -Fq 'desktop-1176 diagnostic preference currently disables all inserts' log
grep -Fq 'Remove this preference file to restore automatic loading' log
printf 'off\n' > "$tmp/home/.config/open-apollo/desktop-1176"
if grep -Fq 'switch DAW plug-ins off' log; then exit 1; fi
rm "${direct_marker%/*}/desktop-live-inputs"
if grep -Fq 'for direct input monitoring or to recover ordinary audio after a failed start.' log; then exit 1; fi
[[ ! -e "$bx_stereo_bundle" && ! -e "$audio/mixer-engine/audio/oa-bx20st-desktop" ]]
[[ ! -e "$eqp_stereo_bundle" ]]
[[ ! -e "$amp_bundle" ]]
[[ ! -e "$gray_stereo_bundle" ]]
touch "$eqp_stereo_marker" "$gray_stereo_marker" "$amp_marker"
run --prefix "$prefix" "${live[@]}"
[[ -f "$amp_bundle/Contents/.installed-by-uaconsole" && ! -e "$audio/mixer-engine/audio/oa-ampeg-desktop" ]]
diff -qr --exclude=.installed-by-uaconsole -- "$eqp_stereo_source" "$eqp_stereo_bundle"
[[ -f "$gray_stereo_bundle/Contents/.installed-by-uaconsole" && ! -e "$audio/mixer-engine/audio/oa-grayst-desktop" ]]
[[ -f "$eqp_stereo_bundle/Contents/.installed-by-uaconsole" && ! -e "$audio/mixer-engine/audio/oa-eqpst-desktop" ]]
env -i HOME="$tmp/home" PATH="$tmp/bin" python3 -BEs - "$audio" "$prefix" <<'CHECK'
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1] + "/tools")
import oa_console_twin as twin
twin.profile.ROOT = Path(sys.argv[2]) / "usr/lib/open-apollo/twin-service"
assert twin.insert_options() == ("off", ["off", "1176", "gray", "eqpst", "grayst", "ampeg", "live"])
CHECK

# Give every class a build and marker, including the offline diagnostics.
# A family opt-in adds just the three mono Virtual titles to the full install.
catalog="$tmp/catalog"
service="$catalog/usr/lib/open-apollo/twin-service"
mkdir -p "$service"
touch "$service"/desktop-{live,live-4,1176}
python3 -IB - "$repo/vst3/classics.json" "$source_bundle" "$service" <<'PY'
import json, shutil, sys
from pathlib import Path
catalog, source, service = map(Path, sys.argv[1:])
for key in json.loads(catalog.read_bytes()):
    (service / ("desktop-" + key)).touch()
    name = "OpenApollo" + key.upper()
    dest = source.with_name(name + ".vst3")
    if not dest.exists():
        shutil.copytree(source, dest)
        module = dest / "Contents/x86_64-linux/OpenApollo1176.so"
        module.rename(module.with_name(name + ".so"))
PY
# The fake live owner publishes the list compiled into its build. A
# missing key must be detected before replacing the working app.
mock_live_titles() {
    python3 -IB - "$repo/vst3/classics.json" "$1" > "${helper%/*}/oa-live-desktop" <<'PY'
import json, sys
from pathlib import Path
print('#!/bin/sh')
print('[ "$1" = --list-titles ] || exit 1')
for key in ["1176", *json.loads(Path(sys.argv[1]).read_bytes())]:
    if key != sys.argv[2]:
        print("echo", key)
PY
}
for mode in ordinary legacy precision rollback; do
    case "$mode" in
        legacy) touch "$service/desktop-precision" ;;
        precision)
            touch "$service/desktop-precision-daw-v2"
            if run --prefix "$catalog" "${live[@]}" 2>error; then exit 1; fi
            grep -Fq 'Rebuild oa-live-desktop with the full set' error
            mock_live_titles pdelay
            if run --prefix "$catalog" "${live[@]}" 2>error; then exit 1; fi
            grep -Fq 'Rebuild oa-live-desktop with support for pdelay.' error
            mock_live_titles ""
            saved="${source_bundle%/*}/OpenApolloEQPST.vst3"
            mv "$saved" "$saved.parked"
            if run --prefix "$catalog" "${live[@]}" 2>error; then exit 1; fi
            grep -Fq 'Build OpenApolloEQPST alongside oa-live-desktop' error
            [[ -d "$catalog/.vst3/OpenApolloEQPST.vst3" && ! -e "$catalog/.vst3/OpenApolloPDELAY.vst3" ]]
            mv "$saved.parked" "$saved"
            ;;
        rollback)
            rm "$service/desktop-precision-daw-v2"
            previous=("$catalog/lib/open-apollo/console/mixer-engine/audio/oa-live-desktop"
                      "$catalog"/.vst3/OpenApollo*.vst3)
            before="$(stat -c '%i %n' "${previous[@]}")"
            # Reconfiguring in place can leave an old EQPST bundle beside
            # a new helper that no longer includes the title.
            mock_live_titles eqpst
            if run --prefix "$catalog" "${live[@]}" 2>error; then exit 1; fi
            grep -Fq 'Rebuild oa-live-desktop with support for eqpst.' error
            [[ "$(stat -c '%i %n' "${previous[@]}")" == "$before" ]]
            # A clean subset build also lacks the bundle itself. Keep
            # the previous installation while its service marker remains.
            mv "$saved" "$saved.parked"
            if run --prefix "$catalog" "${live[@]}" 2>error; then exit 1; fi
            grep -Fq 'Build OpenApolloEQPST alongside oa-live-desktop' error
            [[ "$(stat -c '%i %n' "${previous[@]}")" == "$before" ]]
            # First-time installs may select a smaller set of built titles.
            subset="$tmp/subset"
            subset_service="$subset/usr/lib/open-apollo/twin-service"
            mkdir -p "$subset_service"
            touch "$subset_service"/desktop-{live,live-4,1176,gray,eqpst}
            run --prefix "$subset" "${live[@]}"
            [[ -d "$subset/.vst3/OpenApolloGRAY.vst3" && ! -e "$subset/.vst3/OpenApolloEQPST.vst3" ]]
            mv "$saved.parked" "$saved"
            mock_live_titles ""
            ;;
    esac
    run --prefix "$catalog" "${live[@]}"
    if [[ "$mode" == precision ]]; then grep -Fq 'Precision Mix Rack effects use Virtual 1 in mono.' log; fi
    env -i HOME="$tmp/home" PATH="$tmp/bin" python3 -IB - "$catalog" "$service" "$mode" <<'PY'
from pathlib import Path
import sys
root = Path(sys.argv[1])
sys.path.insert(0, str(root / "lib/open-apollo/console/tools"))
import oa_console_twin as twin
twin.profile.ROOT = Path(sys.argv[2])
expected = {"1176", *twin.classic_catalog()} - {"bx20", "bx20st", "reve", *twin.profile.PRECISION}
if sys.argv[3] == "precision":
    expected.update(("pdelay", "pdelayl", "preflect"))
assert {p.name for p in (root / ".vst3").iterdir()} == {"OpenApollo" + k.upper() + ".vst3" for k in expected}
assert set(twin.insert_options()[1]) == {"off", "live", *expected}
PY
done

rm "$four_marker" "$direct_marker"
run --prefix "$prefix" "${live[@]}"
[[ ! -e "$amp_bundle" && ! -e "$gray_stereo_bundle" ]]
rm "$amp_marker" "$gray_stereo_marker"
[[ ! -e "$bx_bundle" ]]
[[ ! -e "$bx_stereo_bundle" && ! -e "$eqp_stereo_bundle" && ! -e "$rev_bundle" ]]
rm "$ln_marker" "$live_marker" "$bx_marker" "$rev_marker"
touch "$dual_marker"
if run --prefix "$prefix" "${live[@]}" 2>error; then exit 1; fi
grep -q 'Install the service with --live-inserts' error
[[ -x "$live_worker" && -d "$extra" ]]
rm "$marker" "$dual_marker"
run --prefix "$prefix" "${legacy[@]}"
[[ ! -e "$extra" && ! -e "$extra_helper" && -x "$companion" && ! -e "$live_worker" && ! -e "$bx_bundle" ]]
touch "$marker"
run --prefix "$prefix" "${legacy[@]}"
retired="$vst3_dir/OpenApolloRETIRED.vst3"
mkdir -p "$retired/Contents"
touch "$retired/Contents/.installed-by-uaconsole"
run --prefix "$prefix" --uninstall
[[ ! -e "$retired" ]]
[[ ! -e "$extra" && ! -e "$extra_helper" && -e "$marker" && -e "$vst3_dir/Unrelated.vst3/personal" ]]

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
