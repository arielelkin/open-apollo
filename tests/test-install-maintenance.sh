#!/usr/bin/env bash
# Two target kernels and a simulated service upgrade. No DKMS, root or devices.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# DKMS sources the configuration again for each target, including updates.
dkms_tree="$tmp/dkms"
mkdir -p "$tmp/modules/clang/build/include/config" "$tmp/modules/gcc/build/include/config"
touch "$tmp/modules/clang/build/include/config/CC_IS_CLANG"
sed "s|/lib/modules/|$tmp/modules/|g" "$repo/driver/dkms.conf" > "$tmp/dkms.conf"
for kernelver in clang gcc; do
    # shellcheck source=driver/dkms.conf
    source "$tmp/dkms.conf"
    expected="make -C $tmp/modules/$kernelver/build M=$dkms_tree/$PACKAGE_NAME/$PACKAGE_VERSION/build modules"
    if [ "$kernelver" = clang ]; then expected+=" CC=clang"; fi
    [ "${MAKE[0]}" = "$expected" ] || { echo "Unexpected build command: ${MAKE[0]}"; exit 1; }
done
echo "PASS: DKMS uses each target kernel's compiler"

# Source only the installer functions. Redirect its unit check to a fake
# installation and leave no real service or module commands on PATH.
mkdir -p "$tmp/scripts" "$tmp/mixer-engine" "$tmp/bin"
touch "$tmp/ua-mixer-daemon.service" "$tmp/mixer-engine/ua_mixer_daemon.py"
ln -s "$(command -v grep)" "$tmp/bin/grep"
cp "$repo/scripts/oa-log.sh" "$tmp/scripts/"
touch "$tmp/ua_apollo0"
sed "s|/etc/systemd/user/|$tmp/|g; s|/dev/ua_apollo0|$tmp/ua_apollo0|g;
     s|/usr/lib/open-apollo/twin-service|$tmp/service|g; s|/run/open-apollo-twin.active|$tmp/lease|g" \
    "$repo/scripts/install.sh" > "$tmp/scripts/install.sh"
# shellcheck source=scripts/install.sh
source "$tmp/scripts/install.sh"

# Stop the test at the first side effect if the preflight ever regresses.
for conflict in service lease; do
    touch "$tmp/$conflict"
    (
        PATH="$tmp/bin"
        desktop_user() { echo tester; }
        oa_log_start() { exit 2; }
        main --yes --skip-init --no-dkms
    ) > "$tmp/out" && exit 1
    grep -q 'driver/twin-service/README.md' "$tmp/out"
    rm "$tmp/$conflict"
done
echo "PASS: generic installation refuses Twin service ownership before any changes"

upgrade() (
    local mode=$1 restarted=""
    if [ "$mode" = unchanged ]; then restarted=ua-mixer-daemon@0.service; fi
    PATH="$tmp/bin"
    SUDO_USER=tester
    APOLLO_PCIE=fixture
    : > "$tmp/calls"
    id() { echo 1000; }
    sleep() { :; }
    sudo() { :; }
    pkill() { echo "unexpected process kill: $*" >> "$tmp/calls"; }
    as_desktop_user() {
        echo "$*" >> "$tmp/calls"
        case "$3" in
            list-units)
                echo 'ua-mixer-daemon@0.service loaded active running'
                echo 'ua-mixer-daemon@2.service loaded active running'
                echo 'ua-mixer-daemon@11.service loaded active running'
                echo 'ua-mixer-daemon@other.service loaded active running' ;;
            restart) restarted=$4 ;;
            is-active) [ "$5" = "$restarted" ] && [ "$mode" != inactive ] ;;
            start) [ "$mode" != instance-failed ] ;;
        esac
    }
    run_sudo() {
        echo "$1" >> "$tmp/calls"
        case "$1" in
            rmmod) [ "$mode" != busy ] ;;
            modprobe) [ "$mode" != load-failed ] ;;
            dmesg) echo 'audio extension connected' ;;
        esac
    }
    lsmod() { echo ua_apollo; }
    cat() { echo old; }
    modinfo() { if [ "$mode" = unchanged ]; then echo old; else echo new; fi; }
    apollo_pci_bdf() { echo fixture; }
    apollo_bound_driver() { echo ua_apollo; }
    seq() { echo 1; }
    aplay() { echo Apollo; }
    dmesg() {
        echo "verify link" >> "$tmp/calls"
        if [ "$mode" = bad-link ]; then echo "PCIe error detected"; fi
    }
    # On a refused unload the same @0 instance must be restored.
    setup_audio > "$tmp/out" || true
    echo "${STEP_STATUS[init]} ${STEP_STATUS[daemon]:-skipped} $NEEDS_REBOOT" >> "$tmp/calls"
)

upgrade normal
diff -u - "$tmp/calls" <<'EOF'
systemctl --user list-units --state=active --plain --no-legend ua-mixer-daemon@*.service
systemctl --user stop ua-mixer-daemon.service ua-mixer-daemon@0.service ua-mixer-daemon@2.service ua-mixer-daemon@11.service
rmmod
modprobe
dmesg
verify link
install
systemctl --user daemon-reload
systemctl --user is-active --quiet ua-mixer-daemon@0.service
systemctl --user enable ua-mixer-daemon.service
systemctl --user restart ua-mixer-daemon.service
systemctl --user is-active --quiet ua-mixer-daemon.service
systemctl --user start ua-mixer-daemon@2.service ua-mixer-daemon@11.service
ok ok 0
EOF
echo "PASS: active instances return only after driver verification"

upgrade busy
grep -qx 'ok ok 1' "$tmp/calls"
grep -qx 'systemctl --user restart ua-mixer-daemon@0.service' "$tmp/calls"
grep -qx 'systemctl --user start ua-mixer-daemon@2.service ua-mixer-daemon@11.service' "$tmp/calls"
if grep -Eq 'modprobe|unexpected process kill|(enable|restart) ua-mixer-daemon.service' "$tmp/calls"; then exit 1; fi
echo "PASS: an independent holder keeps the old driver and its managed instances"

upgrade unchanged
grep -qx 'ok ok 0' "$tmp/calls"
grep -qx 'systemctl --user restart ua-mixer-daemon@0.service' "$tmp/calls"
if grep -Eq 'rmmod|modprobe|--user stop|enable ua-mixer-daemon.service' "$tmp/calls"; then exit 1; fi
echo "PASS: unchanged driver keeps the existing device zero instance"

for failure in bad-link load-failed; do
    upgrade "$failure"
    grep -q '^fail skipped ' "$tmp/calls"
    if grep -Eq 'systemctl --user (start|restart)' "$tmp/calls"; then exit 1; fi
done
echo "PASS: no mixer restart after a failed load or link verification"

upgrade inactive
grep -qx 'ok fail 0' "$tmp/calls"
grep -q 'ports 4710/4720' "$tmp/out"
upgrade instance-failed
grep -qx 'ok fail 0' "$tmp/calls"
echo "PASS: inactive primary and failed secondary mixer starts are reported"
