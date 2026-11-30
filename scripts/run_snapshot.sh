#!/bin/sh
# Daily corpus snapshot. Safe to run from cron on the box.
set -eu
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$ROOT"
exec python3 "$ROOT/collector/collect.py" "$@"
