#!/usr/bin/env bash
# Backs up, updates, checks and restarts. Goes back by itself if the new version does not start.
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/install.sh" --update "$@"
