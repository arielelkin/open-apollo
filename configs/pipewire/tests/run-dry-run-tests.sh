#!/bin/bash
# Compare setup-apollo-io.sh --dry-run -v --virtual (and --extra, except for the x4 captures) against the saved
# output for every io_map fixture in this directory.
#
#   configs/pipewire/tests/run-dry-run-tests.sh            check
#   configs/pipewire/tests/run-dry-run-tests.sh --update   rewrite the .expected files
#
# x4-io_map-48k.txt and x4-io_map-192k.txt are x4 captures. The snapshots
# retain the original x4 routing with explicit target policy added.
# The Twin MkII DUO map and analog strip lines were captured on native Thunderbolt 2. Other maps are
# synthesized from devices/*.json by tools/gen-io-map-fixture.py.

set -u
unset CDPATH
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
cd "$ROOT" || exit 1

update=0
[ "${1:-}" = "--update" ] && update=1
fail=0
check_map() {
    local exp=$1 out
    shift
    if ! out="$(bash configs/pipewire/setup-apollo-io.sh --dry-run "$@" 2>&1)"; then
        printf 'FAIL %s\n%s\n' "$exp" "$out"
        fail=1
    elif [ "$update" = 1 ]; then
        printf '%s\n' "$out" > "$exp"
        echo "wrote $exp"
    elif [ "$out" = "$(cat "$exp" 2>/dev/null)" ]; then
        echo "ok   $exp"
    else
        echo "FAIL $exp"
        diff <(printf '%s\n' "$out") "$exp" | head -20
        fail=1
    fi
}

# Force all Virtual pairs to exercise the map independently of strip state.
# AUX4/5 is Virtual 1+2 on the MkII but physical LINE 3/4 on x4 playback.
for f in configs/pipewire/tests/*-io_map-*.txt; do
    case "$f" in
        *x4-io_map-48k.txt|*x4-io_map-192k.txt) extra="" ;;   # captures: the pre-multi-model set
        *) extra="--extra" ;;
    esac
    check_map "${f%.txt}.expected" -v $extra --virtual --io-map "$f"
done

# By default both Virtual strips must be live. Only 1+2 qualify on the x4
# (Virtual 4 is queued). The MkII has just two live analog strips.
for spec in x4:virtual twin-mkii:analog; do
    base=configs/pipewire/tests/${spec%:*}
    check_map "$base-virtual-auto.expected" --io-map "$base-io_map-48k.txt" \
        --dsp-state "$base-dsp_state-${spec#*:}.txt"
done
exit $fail
