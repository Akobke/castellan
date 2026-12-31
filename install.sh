#!/usr/bin/env bash
# Installs, updates, checks and removes Castellan. Run it from the folder that contains it, as the user the agent should run as.
#
#   ./install.sh              install, or repair an installation
#   ./install.sh --check      say what is present and what is missing; changes nothing
#   ./install.sh --update     back up, update, restart, check; goes back by itself if anything fails
#   ./install.sh --rollback   undo the last update; messages and memories stay
#   ./install.sh --uninstall  remove the service and the program environment; keeps your configuration and data
#
# Options: --yes (no questions), --no-service, --no-browser, --no-claude, --purge (with --uninstall: also delete all data)
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/env.sh
. "$root/scripts/env.sh"
os="$(uname -s)"
label="com.castellan.agent"
plist="$HOME/Library/LaunchAgents/$label.plist"
unit="${CASTELLAN_UNIT:-/etc/systemd/system/castellan.service}"  # the variable is for tests
command_link="$HOME/.local/bin/castellan"
action=install_castellan; yes=""; service=1; browser=1; claude=1; purge=""

while [ $# -gt 0 ]; do
  case "$1" in
    --check) action=check ;; --update) action=update ;; --rollback) action=rollback ;; --uninstall) action=uninstall ;;
    --yes|-y) yes=1 ;; --no-service) service="" ;; --no-browser) browser="" ;; --no-claude) claude="" ;; --purge) purge=1 ;;
    --help|-h) sed -n '2,11p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
note() { printf '  %s\n' "$*"; }
die()  { printf '\nerror: %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }
interactive() { [ -z "$yes" ] && [ -t 0 ]; }
ask()  { # question, default (y or n)
  interactive || { [ "$2" = y ]; return; }
  local answer
  read -r -p "  $1 [$([ "$2" = y ] && echo Y/n || echo y/N)] " answer
  case "${answer:-$2}" in [Yy]*) return 0 ;; *) return 1 ;; esac
}
# `command` skips the functions in this file: as root, `as_root install ...` must mean the system's install.
as_root() { if [ "$(id -u)" = 0 ]; then command "$@"; elif have sudo; then sudo "$@"; else die "this step needs administrator rights and sudo is missing: $*"; fi; }
castellan() { "$root/scripts/castellan.sh" "$@"; }

find_python() {
  local c
  for c in python3.13 python3.12 python3.11 python3.14 python3 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    if have "$c" && "$c" -c 'import sys, venv, ensurepip; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then command -v "$c"; return 0; fi
  done
  return 1
}
find_codex() { command -v codex 2>/dev/null || { [ -x "$HOME/.local/bin/codex" ] && echo "$HOME/.local/bin/codex"; }; }
find_claude() { command -v claude 2>/dev/null || { [ -x "$HOME/.local/bin/claude" ] && echo "$HOME/.local/bin/claude"; }; }
has_systemd() { [ "$os" = Linux ] && [ -d /run/systemd/system ]; }

# Service control
service_installed() { if [ "$os" = Darwin ]; then [ -f "$plist" ]; else [ -f "$unit" ]; fi; }
service_folder() { # the folder the installed service runs from
  if [ "$os" = Darwin ]; then /usr/libexec/PlistBuddy -c "Print :WorkingDirectory" "$plist" 2>/dev/null || true
  else sed -n 's/^WorkingDirectory=//p' "$unit" | head -n 1 | sed 's/%%/%/g'; fi
}
own_service() { # stop here if the service belongs to another copy of Castellan
  local folder
  service_installed || return 0
  folder="$(service_folder)"
  if [ -z "$folder" ] || [ "$folder" -ef "$root" ]; then return 0; fi
  if [ ! -d "$folder" ] && ! as_root test -d "$folder"; then return 0; fi  # that copy was moved or deleted
  die "the installed service belongs to the copy in $folder, not to this one in $root. Nothing was changed.
$1"
}
service_stop() {
  service_installed || return 0
  if [ "$os" = Darwin ]; then
    launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
    for _ in $(seq 60); do launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1 || break; sleep 1; done
  else as_root systemctl stop castellan; fi
}
service_start() {
  service_installed || return 0
  if [ "$os" = Darwin ]; then launchctl bootstrap "gui/$(id -u)" "$plist"; else as_root systemctl restart castellan; fi
}
service_install() {
  local file
  if [ "$os" = Darwin ]; then
    mkdir -p "$HOME/Library/LaunchAgents"
    file="$(mktemp)"; castellan service-file launchd > "$file"
    service_stop
    mv "$file" "$plist"; chmod 644 "$plist"
    note "Installed the launchd agent. It runs while you are logged in."
  elif has_systemd; then
    file="$(mktemp)"; castellan service-file systemd > "$file"
    as_root install -m 644 "$file" "$unit"; rm -f "$file"
    as_root systemctl daemon-reload
    as_root systemctl enable castellan
    note "Installed the systemd service. It starts with the machine."
  else
    note "systemd is not running here, so no service was installed. Start the agent with: scripts/run.sh"; service=""; return 0
  fi
  service_start
}
port() { castellan config get dashboard.port 2>/dev/null; }
wait_ready() { # seconds
  local p; p="$(port)"
  for _ in $(seq "$1"); do curl -fsS -m 3 "http://127.0.0.1:$p/api/session" >/dev/null 2>&1 && return 0; sleep 1; done
  return 1
}

dependencies() {
  export PYTHONWARNINGS=ignore  # build tools print deprecation notes that mean nothing here
  "$python" -m pip install -q --upgrade pip
  if ! "$python" -m pip install -q -e "${root}[dev,browser,embeddings]"; then
    note "An optional package could not be installed. Continuing with the required ones."
    "$python" -m pip install -q -e "${root}[dev]"
  fi
}

check() {
  local bad=0 where
  say "System"
  # shellcheck disable=SC1091
  note "$os $(uname -m)$([ -r /etc/os-release ] && . /etc/os-release && echo ", $PRETTY_NAME")"
  for tool in git curl; do if have "$tool"; then note "ok       $tool"; else note "missing  $tool"; bad=1; fi; done
  if where="$(find_python)"; then note "ok       $("$where" --version) ($where)"; else note "missing  Python 3.11 or newer (install.sh gets it for you)"; bad=1; fi
  if where="$(find_claude)"; then note "ok       Claude Code CLI ($where)"; else note "missing  Claude Code CLI (install.sh offers to install it)"; bad=1; fi
  if where="$(find_codex)"; then note "ok       Codex CLI ($where)"; else note "optional Codex CLI, for a ChatGPT plan (install.sh offers to install it)"; fi
  if [ "$os" = Linux ] && ! has_systemd; then note "note     systemd is not running; the agent would not start by itself"; fi
  if [ ! -x "$python" ]; then note "Castellan is not installed yet. Run ./install.sh"; return 1; fi
  say "Castellan"
  castellan doctor || bad=1
  return "$bad"
}

install_packages() {
  local need=()
  have git || need+=(git)
  have curl || need+=(curl)
  if [ "$os" = Darwin ]; then
    [ ${#need[@]} = 0 ] || die "install the Command Line Tools first: xcode-select --install"
  elif have apt-get; then
    [ -d /etc/ssl/certs ] || need+=(ca-certificates)
    find_python >/dev/null || need+=(python3 python3-venv)
    have ssh || need+=(openssh-client)  # for other servers
    if [ ${#need[@]} -gt 0 ]; then note "Installing ${need[*]}"; as_root apt-get update -qq; as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${need[@]}" >/dev/null; fi
  elif [ ${#need[@]} -gt 0 ]; then
    if have dnf; then as_root dnf install -y -q "${need[@]}"; elif have pacman; then as_root pacman -S --noconfirm "${need[@]}"; else die "install these first: ${need[*]}"; fi
  fi
}

make_environment() {
  if [ -x "$python" ] && "$python" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then return 0; fi
  local base uv
  if base="$(find_python)"; then
    note "Using $("$base" --version)"
    "$base" -m venv --clear "$root/.venv"
  else
    note "This system has no Python 3.11 or newer. Getting a private copy with uv (https://docs.astral.sh/uv/); the system Python stays as it is."
    uv="$(command -v uv || true)"
    if [ -z "$uv" ]; then
      curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 UV_INSTALL_DIR="$HOME/.local/bin" sh >/dev/null 2>&1 || die "uv could not be installed; install Python 3.11 or newer and run this again"
      uv="$HOME/.local/bin/uv"
    fi
    "$uv" venv -q --clear --seed --python 3.12 "$root/.venv"
  fi
}

setup_claude() {
  local bin
  if ! bin="$(find_claude)"; then
    note "The Claude Code CLI lets the agent use your Claude plan."
    if ask "Install it with Anthropic's installer (https://claude.ai/install.sh)?" y; then
      curl -fsSL https://claude.ai/install.sh | bash || note "That did not work. See https://code.claude.com/docs/en/setup"
    fi
    bin="$(find_claude)" || { note "Continuing without Claude. Ollama and OpenRouter work without it."; return 0; }
  fi
  if env -u ANTHROPIC_API_KEY -u ANTHROPIC_AUTH_TOKEN "$bin" auth status 2>/dev/null | grep -Eq '"loggedIn": *true'; then note "Claude Code is signed in."; return 0; fi
  note "Claude Code is not signed in. Use your Claude plan (Pro or higher), not an API key."
  if interactive && ask "Sign in now? It shows a link to open in any browser." y; then
    env -u ANTHROPIC_API_KEY -u ANTHROPIC_AUTH_TOKEN "$bin" auth login || note "Not signed in. Run this later: claude auth login"
  else note "Run this later: claude auth login"; fi
}

setup_chatgpt() {
  local bin
  if ! bin="$(find_codex)"; then
    note "Optional: OpenAI's Codex CLI lets the agent use your ChatGPT plan as well."
    if ask "Install it with OpenAI's installer (https://chatgpt.com/codex/install.sh)?" n; then
      curl -fsSL https://chatgpt.com/codex/install.sh | sh || note "That did not work. See https://github.com/openai/codex"
    fi
    bin="$(find_codex)" || { note "Continuing without ChatGPT."; return 0; }
  fi
  if "$bin" login status >/dev/null 2>&1; then note "Codex is signed in."; return 0; fi
  if interactive && ask "Sign in to ChatGPT now? It shows a link and a code for any browser." y; then
    "$bin" login --device-auth || note "Not signed in. Use /login in Discord later, or run: codex login --device-auth"
  else note "Sign in later with /login in Discord, or run: codex login --device-auth"; fi
}

setup_discord() {
  local id
  if [ "$(castellan config get access.owner_id 2>/dev/null)" != 0 ]; then note "Already configured."; return 0; fi
  if ! interactive || ! ask "Set up Discord now? You need a bot token (docs/DISCORD.md shows how)." y; then note "Later: docs/DISCORD.md"; return 0; fi
  note "The token is stored in $data/secrets, readable only by you."
  castellan set-secret DISCORD_TOKEN || return 0
  read -r -p "  Your numeric Discord user ID: " id
  castellan set-owner "$id" || note "Run this later: castellan set-owner <id>"
  read -r -p "  ID of the agent's server (empty for direct messages only): " id
  if [ -n "$id" ]; then castellan config set discord.guild_id "$id"; fi
  castellan discord-invite || true
}

setup_telegram() {
  if grep -q '^CASTELLAN_TELEGRAM_TOKEN=' "$data/secrets/castellan.env" 2>/dev/null; then note "Already configured."; return 0; fi
  if ! interactive || ! ask "Set up Telegram too? You need a bot token (docs/TELEGRAM.md shows how)." n; then note "Optional, also later: docs/TELEGRAM.md"; return 0; fi
  note "The token is stored in $data/secrets, readable only by you."
  castellan set-secret TELEGRAM_TOKEN || return 0
  pair=1
}

setup_password() {
  local tries
  for tries in 1 2 3; do
    castellan set-password && return 0
    if [ $? = 130 ]; then exit 130; fi  # Ctrl+C
  done
  note "No password after $tries tries. Set it later with: castellan set-password"
}

install_castellan() {
  case "$os" in Linux|Darwin) ;; *) die "Linux and macOS are supported, not $os" ;; esac
  if [ -n "$service" ]; then own_service "To use this copy instead, run ./uninstall.sh there first; your data stays. To install this one without a service, add --no-service."; fi
  if [ "$(id -u)" = 0 ]; then note "Running as root: the agent will have full control of this machine. A normal user with sudo is safer."; ask "Continue as root?" y || exit 1; fi
  say "1. System packages"; install_packages; note "Done."
  say "2. Python environment"; make_environment; dependencies; note "Done."
  if [ -n "$browser" ]; then
    say "3. Browser"
    if [ "$os" = Linux ] && have apt-get; then
      # Playwright's own program needs libatomic1, also to install the other libraries. A minimal Debian does not have it.
      if ! { as_root apt-get update -qq && as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq libatomic1 &&
             as_root "$python" -m playwright install-deps chromium; } >/dev/null 2>&1; then note "Some browser libraries could not be installed."; fi
    fi
    if "$python" -m playwright install chromium >/dev/null 2>&1; then note "Chromium is ready."; else note "Chromium could not be installed. The agent works without it; try later: .venv/bin/playwright install chromium"; fi
  fi
  say "4. Configuration and data"
  castellan init | sed 's/^/  /'
  mkdir -p "$(dirname "$command_link")"
  if [ ! -e "$command_link" ] || [ -L "$command_link" ]; then ln -sf "$root/scripts/castellan.sh" "$command_link"; fi
  case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) note "Add ~/.local/bin to your PATH to use the castellan command." ;; esac
  if [ -n "$claude" ]; then say "5. Claude and ChatGPT"; setup_claude; setup_chatgpt; fi
  say "6. Dashboard password"
  if grep -q '^DASHBOARD_PASSWORD_HASH=' "$data/secrets/castellan.env" 2>/dev/null; then note "Already set."
  elif interactive; then setup_password
  else note "Set it with: castellan set-password"; fi
  say "7. Discord and Telegram"; setup_discord; setup_telegram
  say "8. Service"
  if [ -n "$service" ]; then service_install; else note "Skipped. Start the agent with: scripts/run.sh"; fi
  if [ -n "$service" ]; then if wait_ready 60; then note "The agent is running."; else note "The agent does not answer yet. Look at: castellan doctor"; fi; fi
  if [ -n "${pair:-}" ]; then
    if [ -z "$service" ] || ! castellan telegram-pair; then note "Pair your Telegram account while the agent runs: castellan telegram-pair"; fi
  fi
  say "9. Check"; castellan doctor || true
  say "Next steps"
  note "Dashboard:      http://127.0.0.1:$(port)"
  if [ "$os" = Linux ]; then note "From elsewhere: ssh -L $(port):127.0.0.1:$(port) $(id -un)@$(hostname), then open the address above"; fi
  note "Discord:        send the bot a direct message, and run /setup in its server"
  note "Configuration:  castellan config status"
}

# Updating. Order matters: nothing changes before the backup was read back, and the copy for a rollback is made while the agent is stopped,
# so that every message is in it. CASTELLAN_UPDATE_WAIT is the time a new version gets to answer, in seconds.
patience="${CASTELLAN_UPDATE_WAIT:-90}"
release_of() { printf '%s (%s)' "$(git show "$1:castellan/__init__.py" 2>/dev/null | sed -n 's/^__version__ = "\(.*\)"/\1/p')" "$(git rev-parse --short "$1")"; }
indent() { sed 's/^/  /'; }

updatable() {
  [ -x "$python" ] || die "Castellan is not installed here. Run ./install.sh"
  [ -d "$root/.git" ] || die "this folder is not a Git checkout, so it cannot be updated"
  cd "$root"
  [ -z "$(git status --porcelain --untracked-files=no)" ] || die "this folder has uncommitted changes; commit or discard them first"
}

install_new() { # commit; says what went wrong in $failure
  failure="the new files could not be installed"; git merge -q --ff-only "$1" || return 1
  failure="the new dependencies could not be installed"; git diff --quiet "$previous" HEAD -- pyproject.toml || dependencies || return 1
  failure="the new version cannot answer a test message"; castellan verify --stage code | indent || return 1
  failure="your configuration does not fit the new version"; castellan config validate | indent || return 1
  failure="the data could not be prepared"; castellan init >/dev/null || return 1
  if service_installed && [ -n "$service" ]; then
    failure="the new version does not start"; service_start || return 1
    wait_ready "$patience" || return 1
    [ "$(git rev-parse HEAD)" = "$1" ] || return 1  # it failed three times and was undone before we looked
    failure="the new version runs but failed its checks"
    castellan verify --wait "$patience" ${optional:+"$optional"} | indent || return 1
  else
    failure="the new version failed its checks"; castellan verify --stage stopped | indent || return 1
  fi
}

go_back() { # why
  trap '' INT TERM HUP  # finish this in any case
  say "Going back to $old"
  note "Reason: $1"
  service_stop || true
  if ! "$python" "$data/run/bootguard.py" --now | sed '/^rolled_back$/d' | indent; then
    die "going back did not work by itself. Nothing was deleted. Your data from before the update is in
  $data/run/pre-update.db, $data/run/pre-update-config and $backup
To go back by hand: cd \"$root\" && git reset --hard $previous && castellan restore \"$backup\", then start the service."
  fi
  git diff --quiet "$target" HEAD -- pyproject.toml || dependencies
  service_start
  if service_installed && [ -n "$service" ]; then
    if wait_ready "$patience"; then note "$old is running again."; else note "$old does not answer yet. Look at: castellan doctor"; fi
  fi
  say "Result: NOT updated"
  note "Version:  $old"
  note "Refused:  $new"
  note "Backup:   $backup"
  die "the update did not work and was undone."
}

update() {
  updatable; own_service "Run ./update.sh there."
  git rev-parse '@{upstream}' >/dev/null 2>&1 || die "branch $(git branch --show-current) follows no remote branch"
  git fetch -q
  local previous target old new backup saved optional="" failure=""
  previous="$(git rev-parse HEAD)"; target="$(git rev-parse '@{upstream}')"
  if [ "$previous" = "$target" ]; then say "Castellan is up to date: $(release_of HEAD)"; return 0; fi
  git merge-base --is-ancestor HEAD "$target" || die "this installation has its own commits (perhaps a self-update). Merge them with $(git rev-parse --abbrev-ref '@{upstream}') yourself, then restart the service."
  old="$(release_of "$previous")"; new="$(release_of "$target")"
  say "New in this update"; git --no-pager log --oneline "HEAD..$target" | indent
  ask "Install it? The agent stops for a moment and continues its tasks afterwards." y || return 0

  say "1. Backup"
  saved="$(castellan backup --verify)" || die "the backup failed or could not be read back. Nothing was changed."
  backup="${saved%%$'\n'*}"
  printf '%s\n' "$saved" | indent
  note "The update does not touch what is missing from it."
  if [ "$(castellan verify --was-connected 2>/dev/null)" = no ]; then optional=--discord-optional; fi  # an outage there is not the update's fault

  say "2. Stopping the agent"
  trap 'service_start; die "interrupted. Nothing was changed."' INT TERM HUP
  service_stop
  if ! castellan self-update prepare | indent; then service_start; die "the copy for going back could not be made. Nothing was changed."; fi

  say "3. Installing and checking"
  trap 'go_back "it was interrupted"' INT TERM HUP
  install_new "$target" || go_back "$failure"
  trap - INT TERM HUP

  say "Result: updated"
  note "Before:   $old"
  note "Now:      $new"
  note "Backup:   $backup"
  note "Go back:  cd \"$root\" && ./update.sh --rollback"
  if ! service_installed || [ -z "$service" ]; then note "No service is installed. Start the agent to use the new version."; fi
}

rollback() {
  updatable; own_service "Run ./update.sh --rollback there."
  local current; current="$(git rev-parse HEAD)"
  "$python" "$root/scripts/bootguard.py" --check >/dev/null || die "there is no update to undo"
  ask "Undo the last update? Messages and memories stay. Settings changed since then may go back too; the newer files are kept." y || return 0
  service_stop
  if curl -fsS -m 3 "http://127.0.0.1:$(port)/api/session" >/dev/null 2>&1; then die "the agent is still running; stop it first"; fi
  if ! "$python" "$root/scripts/bootguard.py" --rollback | sed '/^rolled_back$/d' | indent; then service_start; die "the update could not be undone"; fi
  git diff --quiet "$current" HEAD -- pyproject.toml || dependencies
  service_start
  if service_installed && [ -n "$service" ] && ! wait_ready "$patience"; then die "$(release_of HEAD) does not answer. Look at: castellan doctor"; fi
  say "Result: undone"
  note "Before:   $(release_of "$current")"
  note "Now:      $(release_of HEAD)"
}

uninstall() {
  local folders=() config logs f answer
  own_service "To remove that one, run ./uninstall.sh there. To remove only this copy, delete its folder."
  if [ -x "$python" ]; then
    config="$(castellan config status | sed -n 's/^Configuration: *//p')"; logs="$(castellan config status | sed -n 's/^Logs: *//p')"
  else
    config="${CASTELLAN_CONFIG_DIR:-${CASTELLAN_HOME:+$CASTELLAN_HOME/config}}"; config="${config:-${XDG_CONFIG_HOME:-$HOME/.config}/castellan}"
    logs="${CASTELLAN_LOG_DIR:-${CASTELLAN_HOME:+$CASTELLAN_HOME/logs}}"; logs="${logs:-${XDG_STATE_HOME:-$HOME/.local/state}/castellan/logs}"
  fi
  for f in "$config" "$data" "$logs"; do if [ -d "$f" ]; then folders+=("$f"); fi; done
  if [ -n "$purge" ] && [ ! -t 0 ]; then die "--purge deletes your data for good, so it only works when you confirm it in a terminal. Nothing was removed."; fi
  ask "Remove the Castellan service and program environment?" y || exit 0
  service_stop
  if [ "$os" = Darwin ]; then rm -f "$plist"; elif [ -f "$unit" ]; then as_root systemctl disable -q castellan || true; as_root rm -f "$unit"; as_root systemctl daemon-reload; fi
  if [ -L "$command_link" ] && [ "$(readlink "$command_link")" = "$root/scripts/castellan.sh" ]; then rm -f "$command_link"; fi
  rm -rf "$root/.venv"
  say "Castellan is removed. Claude Code, Python and other system packages stay."
  [ ${#folders[@]} -gt 0 ] || return 0
  if [ -n "$purge" ]; then
    say "These folders hold your configuration, conversations, memory, projects, files, backups and credentials:"
    for f in "${folders[@]}"; do note "$f ($(du -sh "$f" 2>/dev/null | cut -f1))"; done
    read -r -p "  This cannot be undone. Type DELETE to remove them: " answer
    if [ "$answer" = DELETE ]; then rm -rf "${folders[@]}"; note "Deleted."; return 0; fi
  fi
  say "Your configuration and data were kept"; for f in "${folders[@]}"; do note "$f"; done
  note "Running ./install.sh again picks them up."
}

"$action"
