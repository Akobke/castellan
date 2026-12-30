#!/usr/bin/env bash
# Service entry point: check the last update, then start.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export CASTELLAN_HOME="${CASTELLAN_HOME:-$HOME/.castellan}"
guard="$CASTELLAN_HOME/run/bootguard.py"
[ -f "$guard" ] || guard="$root/scripts/bootguard.py"
"$root/.venv/bin/python" "$guard" || true
exec "$root/.venv/bin/python" -m castellan serve
