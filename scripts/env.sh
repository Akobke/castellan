# shellcheck shell=bash disable=SC2034
# Sourced by run.sh and castellan.sh: folder settings from the optional .env file next to install.sh.
# Only CASTELLAN_* lines are read, as plain text. Credentials do not belong there.
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -f "$root/.env" ]; then
  while IFS='=' read -r key value || [ -n "$key" ]; do
    case "$key" in
      CASTELLAN_CONFIG_DIR|CASTELLAN_DATA_DIR|CASTELLAN_LOG_DIR|CASTELLAN_HOME)
        value="${value%$'\r'}"; value="${value%\"}"; value="${value#\"}"
        case "$value" in "~"/*) value="$HOME/${value#"~/"}" ;; esac
        if [ -n "$value" ] && [ -z "${!key:-}" ]; then export "$key=$value"; fi ;;
    esac
  done < "$root/.env"
fi
if [ -n "${CASTELLAN_DATA_DIR:-}" ]; then data="$CASTELLAN_DATA_DIR"
elif [ -n "${CASTELLAN_HOME:-}" ]; then data="$CASTELLAN_HOME/data"
else data="${XDG_DATA_HOME:-$HOME/.local/share}/castellan"; fi
export PYTHONPATH="$root"
python="$root/.venv/bin/python"
