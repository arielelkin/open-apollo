#!/usr/bin/env bash
# Offline user install with a fake release build and a disposable home.
set -euo pipefail

repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
cd "$tmp"
mkdir -p home bin target/release art/appearance
touch art/appearance/Appearance.json
for cmd in bash chmod dirname install mkdir mktemp mv rm sed python3; do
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
    env -i PATH="$tmp/bin" HOME="$tmp/home" OA_NO_LOG=1 CONSOLE_RESOURCES="$tmp/art" \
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

run --prefix "$prefix"
grep -Fq 'oa-daemon-client --help' log
run --prefix "$prefix" --uninstall
[[ ! -e "$cli" && ! -e "$prefix/bin/uaconsole" ]]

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
