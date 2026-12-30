#!/usr/bin/env bash
# Backs up, updates, restarts and checks. Goes back by itself if anything fails. With --rollback: undo the last update.
action=--update
if [ "${1:-}" = --rollback ]; then action=--rollback; shift; fi
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/install.sh" "$action" "$@"
