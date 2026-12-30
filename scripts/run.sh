#!/usr/bin/env bash
# Service entry point: check the last update, then start.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -n "${CASTELLAN_DATA_DIR:-}" ]; then data="$CASTELLAN_DATA_DIR"
elif [ -n "${CASTELLAN_HOME:-}" ]; then data="$CASTELLAN_HOME/data"
else data="${XDG_DATA_HOME:-$HOME/.local/share}/castellan"; fi
guard="$data/run/bootguard.py"
[ -f "$guard" ] || guard="$root/scripts/bootguard.py"
"$root/.venv/bin/python" "$guard" || true
cd "$root"
exec "$root/.venv/bin/python" -m castellan serve
