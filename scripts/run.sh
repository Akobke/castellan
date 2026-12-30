#!/usr/bin/env bash
# Service entry point: check the last update, then start.
set -euo pipefail
# shellcheck source=scripts/env.sh
. "$(dirname "${BASH_SOURCE[0]}")/env.sh"
guard="$data/run/bootguard.py"
[ -f "$guard" ] || guard="$root/scripts/bootguard.py"
"$python" "$guard" || true
cd "$root"
exec "$python" -P -m castellan serve
