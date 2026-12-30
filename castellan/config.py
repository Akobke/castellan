"""Configuration: defaults < config.toml < overrides saved from the dashboard.

Secrets never enter this tree. They live in `<home>/.env` (mode 0600) and are
read through `Secrets`, which also tells the logger what to redact.
"""
from __future__ import annotations

import copy
import os
import tempfile
import tomllib
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "agent": {
        "name": "Castellan",
        "instructions": "",
        "workspace": "",  # default <home>/workspace
    },
    "limits": {
        "max_concurrent_tasks": 2,
        "max_concurrent_chats": 2,
        "max_concurrent_agents": 3,
        "max_delegation_depth": 2,
        "max_subagents_per_task": 12,
        "task_timeout_s": 4 * 3600,
        "chat_timeout_s": 1800,
        "max_turns": 80,
        "max_attempts": 3,
        "max_revisions": 2,
        "min_free_memory_mb": 300,
        "retry_backoff_s": 30,
    },
    "orchestration": {"plan": True, "verify": True},
    "claude": {
        "enabled": True,
        "command": "claude",
        "models": ["default", "opus", "sonnet", "haiku"],
        "effort": "",
        "native_web": True,
        # Usage credits are pay-as-you-go. False = stop and wait for the limit to reset.
        "allow_usage_credits": False,
        "stop_at_utilization": 0.97,
    },
    "ollama": {
        "enabled": True,
        "url": "http://127.0.0.1:11434",
        "num_ctx": 16384,
        "embedding_model": "",
        "preferred": {},  # category -> model name
    },
    "openrouter": {
        "enabled": False,
        "url": "https://openrouter.ai/api/v1",
        "daily_limit_usd": 1.0,
        "monthly_limit_usd": 10.0,
        "allowed_models": [],  # glob patterns; paid models must match one
        "blocked_models": ["anthropic/*"],
        "preferred": {},  # category -> model id
        "image_estimate_usd": 0.10,
        "max_output_tokens": 4096,
    },
    "routing": {
        "override": "auto",
        "fallback": True,
        # Background tasks wait for Claude's limit to reset rather than degrade.
        "tasks_wait_for_primary": True,
        "learned": False,
        "learned_min_samples": 8,
        "policies": {
            "conversation": ["claude/default", "ollama/auto"],
            "reasoning": ["claude/default", "ollama/auto"],
            "coding": ["claude/default", "ollama/auto"],
            "infrastructure": ["claude/default", "ollama/auto"],
            "research": ["claude/default", "ollama/auto"],
            "image_generation": ["openrouter/auto"],
            "image_analysis": ["claude/default", "ollama/auto", "openrouter/auto"],
            "embeddings": ["ollama/auto", "local/auto"],
            "classification": ["ollama/auto", "claude/haiku"],
            "background": ["ollama/auto", "claude/haiku"],
        },
    },
    "roles": {},  # role -> {model, tools, instructions}
    "memory": {
        "enabled": True,
        "retrieve_limit": 8,
        "min_score": 0.18,
        "duplicate_similarity": 0.92,
        "half_life_days": 45,
        "archive_after_days": 120,
        "weights": {"semantic": 0.5, "keyword": 0.25, "recency": 0.1, "importance": 0.15},
        "workflow_repeat_threshold": 3,
    },
    "heartbeat": {
        "enabled": True,
        "interval_s": 300,
        "wake_interval_s": 4 * 3600,
        "max_wakes_per_day": 6,
        "consolidate_hour": 4,
        "disk_alert_percent": 90,
        "memory_alert_percent": 95,
        "backup_keep": 7,
    },
    "scheduler": {"tick_s": 5, "missed_grace_s": 3600, "timezone": ""},
    "discord": {
        "enabled": True,
        "owner_ids": [],
        "guild_id": 0,
        "channel_ids": [],  # respond without a mention here
        "notify_channel_id": 0,  # 0 = DM the first owner
        "stream_interval_s": 1.5,
    },
    "dashboard": {"host": "127.0.0.1", "port": 8787, "session_hours": 72, "allowed_hosts": []},
    "browser": {"enabled": True, "headless": True, "timeout_ms": 30000},
    "retention": {"events_days": 30, "tool_calls_days": 60, "logs_mb": 20, "artifacts_days": 90},
    "self_update": {"enabled": True, "require_approval": True},
}

FREE_MAPS = ("roles", "routing.policies", "ollama.preferred", "openrouter.preferred")
SECRET_KEYS = ("DISCORD_TOKEN", "OPENROUTER_API_KEY", "DASHBOARD_PASSWORD_HASH")


def merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def default_home() -> Path:
    return Path(os.environ.get("CASTELLAN_HOME") or Path.home() / ".castellan").expanduser()


class Secrets:
    """The `.env` file. Process environment wins, so systemd credentials work too."""

    def __init__(self, path: Path):
        self.path = path
        self._values: dict[str, str] = {}
        if path.exists():
            for line in path.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    self._values[key.strip()] = value.strip().strip("'\"")

    def get(self, key: str) -> str:
        return os.environ.get(f"CASTELLAN_{key}") or self._values.get(f"CASTELLAN_{key}", "")

    def set(self, key: str, value: str) -> None:
        if key not in SECRET_KEYS:
            raise ValueError(f"unknown secret {key}")
        if any(c in value for c in "\r\n"):
            raise ValueError("secrets cannot contain newlines")
        full = f"CASTELLAN_{key}"
        self._values[full] = value
        lines = self.path.read_text().splitlines() if self.path.exists() else []
        lines = [ln for ln in lines if not ln.strip().startswith(f"{full}=")]
        lines.append(f"{full}={value}")
        fd, tmp = tempfile.mkstemp(dir=self.path.parent)  # mkstemp creates 0600
        with os.fdopen(fd, "w") as handle:
            handle.write("\n".join(lines) + "\n")
        os.replace(tmp, self.path)

    def values(self) -> list[str]:
        return [v for v in (self.get(k) for k in SECRET_KEYS) if v]


class Config:
    def __init__(self, home: Path | None = None, overrides: dict | None = None):
        self.home = Path(home or default_home())
        self.file = self.home / "config.toml"
        self._file_values: dict = {}
        if self.file.exists():
            self._file_values = tomllib.loads(self.file.read_text())
        self._overrides = overrides or {}
        self.secrets = Secrets(self.home / ".env")
        self._rebuild()

    def _rebuild(self) -> None:
        self.data = merge(merge(DEFAULTS, self._file_values), self._overrides)

    def set_overrides(self, overrides: dict) -> None:
        self._overrides = overrides
        self._rebuild()

    def get(self, path: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in path.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    # Directory layout
    @property
    def db_path(self) -> Path:
        return self.home / "castellan.db"

    @property
    def workspace(self) -> Path:
        custom = self.get("agent.workspace")
        return Path(custom).expanduser() if custom else self.home / "workspace"

    def dir(self, name: str) -> Path:
        path = self.home / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def ensure_dirs(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        os.chmod(self.home, 0o700)
        for name in ("artifacts", "skills", "logs", "backups", "browser", "run"):
            self.dir(name)
        self.workspace.mkdir(parents=True, exist_ok=True)


def validate_override(path: str, value: Any) -> Any:
    """Reject settings whose key is unknown or whose type differs from the default."""
    node: Any = DEFAULTS
    parts = path.split(".")
    for i, part in enumerate(parts):
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, dict) and parts[0] in ("roles",) or parts[:2] in (
            ["routing", "policies"], ["ollama", "preferred"], ["openrouter", "preferred"],
        ):
            return value  # free-form maps
        else:
            raise ValueError(f"unknown setting: {'.'.join(parts[: i + 1])}")
    if isinstance(node, dict) and path not in FREE_MAPS:
        raise ValueError(f"{path} is a group of settings; change them one by one")
    if isinstance(node, bool) != isinstance(value, bool):
        raise ValueError(f"{path} expects {type(node).__name__}")
    if isinstance(node, (int, float)) and not isinstance(node, bool):
        if not isinstance(value, (int, float)):
            raise ValueError(f"{path} expects a number")
        if value < 0:
            raise ValueError(f"{path} cannot be negative")
    elif not isinstance(value, type(node)):
        raise ValueError(f"{path} expects {type(node).__name__}")
    return value
