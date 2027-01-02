#!/usr/bin/env bash
# Hardware discovery only. Fake PCI devices, sysfs parents and device nodes.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

satellite_a=0000:01:00.0
satellite_b=0000:02:00.0
apollo=0000:03:00.0
replug=0000:04:00.0
pci="$tmp/sys/bus/pci/devices"
mkdir -p "$tmp"/{scripts,bin,dev} "$pci"/{"$satellite_a","$satellite_b","$apollo","$replug"} \
    "$tmp/sys/class/ua_apollo"/ua_apollo{0,2} "$tmp/sys/class/sound"/card{2,7}
echo 0x000a > "$pci/$satellite_a/subsystem_device"
echo 0x000b > "$pci/$satellite_b/subsystem_device"
echo 0x0013 > "$pci/$apollo/subsystem_device"
echo 0x0013 > "$pci/$replug/subsystem_device"
ln -s "$pci/$satellite_a" "$tmp/sys/class/ua_apollo/ua_apollo0/device"
ln -s "$pci/$satellite_b" "$tmp/sys/class/sound/card2/device"
ln -s "$pci/$apollo" "$tmp/sys/class/ua_apollo/ua_apollo2/device"
ln -s "$pci/$apollo" "$tmp/sys/class/sound/card7/device"
touch "$tmp/dev/ua_apollo"{0,2}

# Source only functions, with system paths redirected and no installation,
# service or driver utilities available on PATH.
sed -e '/^main() {/,$d' -e "s|/sys/|$tmp/sys/|g; s|\"/dev/|\"$tmp/dev/|g" \
    -e 's|eval echo "~$pw_user"|echo "$HOME"|g' "$repo/scripts/install.sh" > "$tmp/scripts/install.sh"
# Exercise the summary without running the installer entry point.
sed -n '/^    # --- Summary ---/,/^    info "Optional:/p' "$repo/scripts/install.sh" > "$tmp/summary"
sed -n '/^    # .*Mixer daemon (systemd user unit)/,/^    # .*Audio test .*─/p' "$repo/scripts/install.sh" > "$tmp/daemon"
cp "$repo/scripts/oa-log.sh" "$tmp/scripts/"
for tool in dirname grep head; do ln -s "$(command -v "$tool")" "$tmp/bin/$tool"; done

(
    export PATH="$tmp/bin" HOME="$tmp" TEST_BUILD=0
    # shellcheck source=scripts/install.sh
    source "$tmp/scripts/install.sh"
    lspci() {
        echo "$*" >> "$tmp/queries"
        [ "$*" = "-D -d 1a00:0002" ] || return 1
        echo "$satellite_a Satellite"
        echo "$satellite_b Satellite"
        if [ "$connected" = 1 ]; then echo "$address Apollo"; fi
    }
    address=$apollo
    connected=0
    sleep() { :; }
    parse_args --skip-init
    run_init
    [[ ${STEP_STATUS[init]} == skipped && ! -e "$tmp/queries" ]]
    echo "PASS: --skip-init bypasses the power-cycle prompt and poll"

    SKIP_INIT=0
    APOLLO_PCIE="$apollo stale"
    run_init
    [[ ${STEP_STATUS[init]} == skipped && -z $APOLLO_PCIE ]]
    read -r query < "$tmp/queries"
    [[ $query == "-D -d 1a00:0002" ]]
    echo "PASS: Satellite-only polling clears an earlier Apollo"

    sleep() { if [ "$1" = 2 ]; then connected=1; fi; }
    wait_for_apollo
    [[ $APOLLO_PCIE == "$apollo Apollo" ]]
    sleep() { address=$replug; }
    wait_for_apollo
    [[ $APOLLO_PCIE == "$replug Apollo" ]]
    waited=0
    sleep() { waited=$((waited + $1)); connected=0; }
    run_init
    [[ ${STEP_STATUS[init]} == skipped && -z $APOLLO_PCIE && $waited == 60 ]]
    echo "PASS: polling survives a change of PCI address and expires after 60s on unplug"

    [[ $(apollo_device_node "$pci/$apollo") == "$tmp/dev/ua_apollo2" ]]
    [[ $(apollo_card_number "$pci/$apollo") == 7 ]]
    [[ -z $(apollo_device_node "$pci/$satellite_b") ]]
    [[ -z $(apollo_card_number "$pci/$satellite_a") ]]
    echo "PASS: only a control node and ALSA card with the matching PCI parent qualify"

    # No real user lookup, service, module, device or mapper commands.
    SUDO_USER=tester AUDIO_VERIFIED="" connected=1 address=$apollo
    id() { echo 1000; }
    sleep() { :; }
    seq() { echo 1; }
    lsmod() { :; }
    dmesg() { :; }
    run_sudo() { if [ "$1" = dmesg ]; then echo "$apollo audio extension connected"; fi; }
    apollo_bound_driver() { echo ua_apollo; }
    wpctl() { return 1; }
    sudo() {
        echo "$*" >> "$tmp/calls"
        case "$*" in
            *"apollo-setup-io --card 7") [ "$scenario" != mapper-failed ] ;;
            *"wpctl status")
                if [ "$scenario" = mapped ]; then
                    printf 'Apollo %s\n' 1 2 3 4 5
                else
                    echo "Unrelated device"
                fi ;;
            *"systemctl --user "*) return 0 ;;
            *) return 1 ;;
        esac
    }
    summary() {
        # shellcheck disable=SC1091
        source "$tmp/summary"
    }
    setup_mixer_daemon() { echo setup_mixer_daemon >> "$tmp/calls"; }
    setup_plugin_hosting() { echo setup_plugin_hosting >> "$tmp/calls"; }
    for scenario in no-card mapper-failed no-nodes; do
        (
            : > "$tmp/calls"
            if [ "$scenario" = no-card ]; then apollo_card_number() { return 1; }; fi
            if run_init > "$tmp/out"; then exit 1; fi
            # shellcheck disable=SC1091
            source "$tmp/daemon"
            if [ "$scenario" = no-card ]; then
                [[ ${STEP_STATUS[init]} == fail ]]
                ! grep -q '^setup_' "$tmp/calls" || exit 1
            else
                [[ ${STEP_STATUS[init]} == ok && ${STEP_STATUS[pipewire]} == fail ]]
                grep -qx setup_mixer_daemon "$tmp/calls"
                grep -qx setup_plugin_hosting "$tmp/calls"
            fi
            case "$scenario" in
                no-card) ! grep -q apollo-setup-io "$tmp/calls" || exit 1 ;;
                mapper-failed)
                    grep -q 'apollo-setup-io --card 7' "$tmp/calls"
                    ! grep -q wpctl "$tmp/calls" || exit 1 ;;
                no-nodes) grep -q 'wpctl status' "$tmp/calls" ;;
            esac
            for NEEDS_REBOOT in 0 1; do
                summary > "$tmp/out"
                grep -q "finished with issues" "$tmp/out"
                ! grep -q "Installation complete" "$tmp/out" || exit 1
            done
        )
    done
    echo "PASS: missing card, failed mapping and missing nodes leave the wizard a warning"

    scenario=mapped
    run_init > "$tmp/out"
    [[ ${STEP_STATUS[init]} == ok && ${STEP_STATUS[pipewire]} == ok ]]
    summary > "$tmp/out"
    grep -q "Installation complete" "$tmp/out"
    echo "PASS: successful mapping still completes setup"
) < /dev/null
