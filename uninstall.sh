#!/usr/bin/env bash
# Removes the service and the program environment. Keeps your configuration and data unless you add --purge and confirm it.
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/install.sh" --uninstall "$@"
