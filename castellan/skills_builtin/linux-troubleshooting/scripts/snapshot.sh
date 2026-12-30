#!/usr/bin/env bash
# Read-only host snapshot for Linux, with a reduced version for macOS.
section() { printf '\n== %s\n' "$1"; }
have() { command -v "$1" >/dev/null 2>&1; }
section "Host"; uname -srm; uptime
if [ "$(uname)" = Darwin ]; then
  sw_vers; section "Memory"; memory_pressure 2>/dev/null | tail -1; sysctl vm.swapusage
  section "Disks"; df -h / /System/Volumes/Data 2>/dev/null
  section "Top processes"; ps -Ao pid,%cpu,%mem,comm -r | head -12
  section "Listening ports"; lsof -nP -iTCP -sTCP:LISTEN 2>/dev/null | awk '{print $1,$2,$9}' | sort -u | head -30
  exit 0
fi
section "Memory (MB)"; free -m
[ -r /proc/pressure/memory ] && { section "Pressure (some = share of time something waited)"; grep -H some /proc/pressure/*; }
section "Disks"; df -hT -x tmpfs -x devtmpfs -x overlay -x squashfs 2>/dev/null
section "Inodes above 80%"; df -iP 2>/dev/null | awk 'NR>1 && $5+0>80' | grep . || echo none
section "Top by CPU"; ps -eo pid,user,%cpu,%mem,state,comm --sort=-%cpu | head -8
section "Top by memory"; ps -eo pid,user,%cpu,%mem,rss,comm --sort=-rss | head -8
if have systemctl; then section "Failed services"; systemctl --failed --no-legend --plain 2>/dev/null | grep . || echo none; fi
if have ss; then section "Listening ports"; ss -tulnH 2>/dev/null | awk '{print $1,$5}' | sort -u; fi
if have journalctl; then
  section "Kernel warnings (this boot)"; journalctl -k -b -p warning --no-pager -q 2>/dev/null | tail -12
  section "Errors in the last hour"; journalctl -p err --since "1 hour ago" --no-pager -q 2>/dev/null | tail -15
fi
[ -f /var/run/reboot-required ] && { section "Reboot"; echo "A reboot is required to finish updates."; }
exit 0
