#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
set -eu
PATH=/usr/bin:/usr/sbin
export PATH
base=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
exec /usr/bin/python3 -I -S -B "$base/driver/twin-service/install.py" "$@"
