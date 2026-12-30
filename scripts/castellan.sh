#!/usr/bin/env bash
# The `castellan` command. install.sh links to it from ~/.local/bin.
set -euo pipefail
self="${BASH_SOURCE[0]}"
while [ -L "$self" ]; do
  target="$(readlink "$self")"
  case "$target" in /*) self="$target" ;; *) self="$(dirname "$self")/$target" ;; esac
done
# shellcheck source=scripts/env.sh
. "$(dirname "$self")/env.sh"
exec "$python" -P -m castellan "$@"  # -P: never load code from the folder it is called in
