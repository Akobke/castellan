---
name: linux-troubleshooting
description: Diagnose a slow, full, unreachable or misbehaving Linux server - CPU, memory, disk, services, logs, network, DNS and boot problems. Also covers basic macOS checks.
tools:
  - name: snapshot
    description: Read-only health snapshot of this host - load, memory pressure, disks and inodes, failed services, top processes, listening ports, recent kernel and service errors.
    script: scripts/snapshot.sh
---

# Linux troubleshooting

Take a `linux_troubleshooting__snapshot` first. Then follow the evidence rather than a checklist, and change one thing at a time.

## Reading the snapshot
- Load above the core count with idle CPU means processes blocked on disk or NFS: `ps -eo state,pid,cmd | awk '$1 ~ /D/'`, then `iostat -xz 1 5`.
- Low "available" memory matters, not low "free". Look for OOM kills: `journalctl -k | grep -i 'out of memory'`.
- Disk full: `du -xh --max-depth=1 / | sort -h | tail`. If du and df disagree, a deleted file is still open: `lsof +L1`; restart its owner.
  Inodes can run out while space is free.
- Failed service: `systemctl status X`, `journalctl -u X -b --no-pager | tail -100`, `systemctl cat X`.
  Validate configuration before a restart (`nginx -t`, `sshd -t`, `visudo -c`, `named-checkconf`).

## Network, from the bottom up
`ip -br addr` → `ip route` → `ping` the gateway → `getent hosts NAME` (DNS) → `ss -tlnp` (is it listening, and on which address?) →
`curl -v` locally, then remotely → firewall (`nft list ruleset`, `ufw status`, cloud security groups).

## Changes that can lock you out
Before you edit sshd, a firewall, network or fstab: copy the file, and schedule a revert, for example
`systemd-run --on-active=5min --unit=undo-net cp /root/backup.conf /etc/real.conf` plus the reload. Cancel it once access is confirmed
(`systemctl stop undo-net.timer`). For fstab run `findmnt --verify` before you reboot.

## Finishing
Say what the cause was and the evidence for it, what you changed, and how you checked. If the cause is not proven, say that.
