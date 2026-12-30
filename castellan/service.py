"""Service definitions for systemd and launchd."""
from __future__ import annotations

import getpass
import os
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
LABEL = "com.castellan.agent"


def _path(home: str) -> str:
    folders = [f"{home}/.local/bin", "/opt/homebrew/bin", "/home/linuxbrew/.linuxbrew/bin", "/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin", "/snap/bin"]
    return ":".join(folders)


def systemd(root: Path = ROOT, user: str = "", home: str = "") -> str:
    def text(value) -> str:  # % starts a specifier in unit files
        return str(value).replace("%", "%%")

    def quoted(value) -> str:
        return '"' + text(value).replace("\\", "\\\\").replace('"', '\\"') + '"'

    return f"""[Unit]
Description=Castellan agent
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
User={user or getpass.getuser()}
WorkingDirectory={text(root)}
Environment={quoted(f"PATH={_path(home or str(Path.home()))}")} CASTELLAN_SERVICE=1
ExecStart=/bin/bash {quoted(root / "scripts/run.sh").replace("$", "$$")}
Restart=always
RestartSec=5
KillMode=mixed
TimeoutStopSec=60

[Install]
WantedBy=multi-user.target
"""


def launchd(root: Path = ROOT, home: str = "", logs: str = "") -> str:
    home = home or str(Path.home())
    out = escape(f"{logs or os.environ.get('TMPDIR', '/tmp')}/service.log")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>{escape(str(root / "scripts/run.sh"))}</string></array>
  <key>WorkingDirectory</key><string>{escape(str(root))}</string>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>{escape(_path(home))}</string><key>CASTELLAN_SERVICE</key><string>1</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ExitTimeOut</key><integer>60</integer>
  <key>StandardOutPath</key><string>{out}</string>
  <key>StandardErrorPath</key><string>{out}</string>
</dict></plist>
"""
