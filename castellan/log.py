"""Structured JSON logs with correlation ids and secret redaction."""
from __future__ import annotations

import contextvars
import json
import logging
import logging.handlers
import re
import sys
import time
from pathlib import Path

task_var: contextvars.ContextVar[str] = contextvars.ContextVar("task_id", default="")
root_var: contextvars.ContextVar[str] = contextvars.ContextVar("root_id", default="")
agent_var: contextvars.ContextVar[str] = contextvars.ContextVar("agent", default="")

_PATTERNS = [
    re.compile(r"sk-(?:ant|or|proj)-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{16,}"),
    re.compile(r"[MN][A-Za-z\d]{23,}\.[\w-]{6}\.[\w-]{27,}"),  # Discord bot token
    re.compile(r"\d{6,12}(?::|%3[Aa])[A-Za-z0-9_-]{30,}"),  # Telegram bot token, also inside an address
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
]
_known: set[str] = set()


def register_secrets(values: list[str]) -> None:
    _known.update(v for v in values if len(v) >= 6)


def redact(text: str) -> str:
    for value in _known:
        text = text.replace(value, "[redacted]")
    for pattern in _PATTERNS:
        text = pattern.sub(lambda m: (m.group(1) if m.lastindex else "") + "[redacted]", text)
    return text


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": record.levelname.lower(),
            "logger": record.name.removeprefix("castellan."),
            "msg": record.getMessage(),
        }
        for key, var in (("task", task_var), ("root", root_var), ("agent", agent_var)):
            if var.get():
                entry[key] = var.get()
        entry.update(getattr(record, "data", None) or {})
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return redact(json.dumps(entry, default=str))


class ConsoleFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = getattr(record, "data", None) or {}
        extra = " ".join(f"{k}={v}" for k, v in data.items())
        task = f" [{task_var.get()}]" if task_var.get() else ""
        line = f"{self.formatTime(record, '%H:%M:%S')} {record.levelname:<7} {record.name}{task} {record.getMessage()} {extra}"
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return redact(line.rstrip())


def setup(log_dir: Path, max_mb: int = 20, console: bool = True) -> None:
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    root.setLevel(logging.INFO)
    file = logging.handlers.RotatingFileHandler(
        log_dir / "castellan.jsonl", maxBytes=int(max_mb * 1024 * 1024), backupCount=5
    )
    file.setFormatter(JsonFormatter())
    root.addHandler(file)
    if console:
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(ConsoleFormatter())
        root.addHandler(stream)
    for noisy in ("httpx", "httpcore", "httpx2", "httpcore2", "uvicorn.access", "discord.gateway", "discord.client", "fastembed"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    for quiet in ("mcp", "client"):  # the MCP SDK logs a traceback for every odd line of a server; mcp_client.py reports what matters
        logging.getLogger(quiet).setLevel(logging.CRITICAL)


def get(name: str) -> logging.Logger:
    return logging.getLogger(f"castellan.{name}")


def event(logger: logging.Logger, msg: str, level: int = logging.INFO, **data) -> None:
    logger.log(level, msg, extra={"data": data})
