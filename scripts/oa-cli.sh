#!/usr/bin/env bash
# Shared by the per-user Console installer and the system uninstall inventory.
OA_CLI_HEADER=$'#!/usr/bin/env python3\n# Installed by open-apollo/scripts/install-uaconsole.sh\n'

oa_managed_cli() {
    local header file="$1" LC_ALL=C
    [[ -f "$file" && ! -L "$file" ]] &&
        IFS= read -r -N "${#OA_CLI_HEADER}" header < "$file" &&
        [[ "$header" == "$OA_CLI_HEADER" ]]
}

# Keep the client and its lazy desktop import together in one Python zip
# application. The installed command needs neither the checkout nor PYTHONPATH.
oa_install_cli() (
    local CLI="$1" REPO="$2"
    if [[ -e "$CLI" || -L "$CLI" ]] && ! oa_managed_cli "$CLI"; then
        warn "Keeping existing $CLI. Move it aside and reinstall to use this version."
        return 0
    fi
    if ! python3 -I -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
        warn "Skipping oa-daemon-client. Install Python 3.9 or newer and rerun this installer."
        return 0
    fi
    local tmp
    tmp="$(mktemp "${CLI%/*}/.oa-daemon-client.XXXXXX")"
    trap 'rm -f -- "$tmp"' EXIT
    python3 -I - "$REPO/tools" "$tmp" "$OA_CLI_HEADER" "${@:3}" <<'PY'
import json
from pathlib import Path
import sys
from zipfile import ZipFile

tools = Path(sys.argv[1])
with open(sys.argv[2], "wb") as out:
    out.write(sys.argv[3].encode("ascii"))
    with ZipFile(out, "w") as app:
        # Match the desktop entry, including custom PipeWire installations.
        app.writestr("desktop.json", json.dumps(sys.argv[4:]))
        app.write(tools / "oa-daemon-client.py", "__main__.py")
        app.write(tools / "oa_desktop.py", "oa_desktop.py")
        app.write(tools / "oa_fx.py", "oa_fx.py")
        app.write(tools / "oa_twin_mkii.py", "oa_twin_mkii.py")
        app.write(tools.parent / "mixer-engine" / "pipewire_dump.py", "pipewire_dump.py")
PY
    chmod 755 -- "$tmp"
    mv -T -- "$tmp" "$CLI"
    ok "$CLI"
    info "Run oa-daemon-client --help to list mixer commands."
)
