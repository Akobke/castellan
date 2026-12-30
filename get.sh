#!/usr/bin/env bash
# Downloads Castellan and runs its installer:
#
#   curl -fsSL https://raw.githubusercontent.com/Akobke/castellan/main/get.sh | bash
#
# Options go to install.sh:  ... | bash -s -- --no-service
# CASTELLAN_DIR chooses the folder (default: ~/castellan). Running it again updates an existing installation.
set -euo pipefail

die() { printf '\nerror: %s\n' "$*" >&2; exit 1; }
as_root() { if [ "$(id -u)" = 0 ]; then "$@"; elif command -v sudo >/dev/null 2>&1; then sudo "$@"; else die "Git is missing and there is no sudo to install it. Install Git, then run this again."; fi; }

service_installed() { [ -f /etc/systemd/system/castellan.service ] || [ -f "$HOME/Library/LaunchAgents/com.castellan.agent.plist" ]; }

need_git() {
  if git --version >/dev/null 2>&1; then return 0; fi
  echo "Installing Git"
  if [ "$(uname -s)" = Darwin ]; then die "install the Command Line Tools first (xcode-select --install), then run this again"
  elif command -v apt-get >/dev/null 2>&1; then as_root apt-get update -qq; as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git ca-certificates >/dev/null
  elif command -v dnf >/dev/null 2>&1; then as_root dnf install -y -q git
  elif command -v pacman >/dev/null 2>&1; then as_root pacman -S --noconfirm git
  else die "install Git first, then run this again"; fi
}

main() { # a function, so that a download that breaks off runs nothing
  local repo="${CASTELLAN_REPO:-https://github.com/Akobke/castellan.git}" dir="${CASTELLAN_DIR:-$HOME/castellan}"
  case "$(uname -s)" in Linux|Darwin) ;; *) die "Linux and macOS are supported, not $(uname -s)" ;; esac
  need_git
  if [ -d "$dir/.git" ] && [ -f "$dir/castellan/schema.py" ]; then
    if [ $# = 0 ] && service_installed && [ "$(readlink "$HOME/.local/bin/castellan" 2>/dev/null)" = "$(cd "$dir" && pwd)/scripts/castellan.sh" ]; then
      echo "Castellan is already installed in $dir. Looking for an update."
      set -- --update
    else
      echo "Using the copy in $dir and finishing the installation"
      git -C "$dir" pull -q --ff-only || echo "It could not be brought up to date, so it is used as it is."
    fi
  elif [ -e "$dir" ] && [ -n "$(ls -A "$dir" 2>/dev/null)" ]; then
    die "$dir exists and holds something else. Choose another folder: curl ... | CASTELLAN_DIR=~/other bash"
  else
    echo "Downloading Castellan to $dir"
    git clone -q "$repo" "$dir"
  fi
  # The script itself arrives on standard input, so the installer's questions are read from the terminal.
  if { : </dev/tty; } 2>/dev/null; then exec "$dir/install.sh" "$@" </dev/tty; else exec "$dir/install.sh" "$@" </dev/null; fi
}

main "$@"
