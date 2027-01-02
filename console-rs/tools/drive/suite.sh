#!/usr/bin/env bash
# Runs the chosen scripts (default all) against the recording fake daemon.
#   tools/drive/suite.sh [UACONSOLE [SCRIPT ...]]
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null && pwd)"
BIN="${1:-${UACONSOLE:-$HERE/../../target/debug/uaconsole}}"
if (($#)); then shift; fi
if (($# == 0)); then set -- "$HERE"/scripts/*.txt; fi
fail=0
log="$(mktemp)" || exit 1
trap 'rm -f -- "$log"' EXIT
for s in "$@"; do
    if python3 "$HERE/run.py" "$s" --uaconsole "$BIN" --script-options >"$log" 2>&1; then
        echo "ok    $(basename "$s")"
    else
        echo "FAIL  $(basename "$s")"; cat "$log"; fail=1
    fi
done
exit $fail
