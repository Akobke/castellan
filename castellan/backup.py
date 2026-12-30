"""Backup, restore and export. Archives leave out credentials unless asked."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
import time
from pathlib import Path

INCLUDE = ("skills", "config.toml", "HEARTBEAT.md")


def create(cfg, include_secrets: bool = False, target: Path | None = None) -> Path:
    """A consistent archive, safe to take while the service runs."""
    target = target or cfg.dir("backups") / f"castellan-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
    with tempfile.TemporaryDirectory(dir=cfg.dir("run")) as tmp:
        copy = Path(tmp) / "castellan.db"
        source, dest = sqlite3.connect(cfg.db_path), sqlite3.connect(copy)
        with dest:
            source.backup(dest)
            dest.execute("DELETE FROM web_sessions")
        source.close()
        dest.close()
        part = target.with_suffix(".part")
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as handle, tarfile.open(fileobj=handle, mode="w:gz") as tar:
            tar.add(copy, "castellan.db")
            for name in INCLUDE + ((".env",) if include_secrets else ()):
                if (cfg.home / name).exists():
                    tar.add(cfg.home / name, name)
        part.rename(target)
    return target


def prune(cfg, keep: int) -> None:
    for old in sorted(cfg.dir("backups").glob("castellan-*.tar.gz"))[:-keep or None]:
        old.unlink()


def restore(cfg, archive: Path) -> Path:
    """Replace the current state with an archive. The service must be stopped. Returns a safety backup of the old state."""
    cfg.ensure_dirs()
    with tempfile.TemporaryDirectory(dir=cfg.dir("run")) as tmp:
        with tarfile.open(archive) as tar:
            tar.extractall(tmp, filter="data")
        staged = Path(tmp)
        check = sqlite3.connect(staged / "castellan.db")
        status = check.execute("PRAGMA integrity_check").fetchone()[0]
        check.close()
        if status != "ok":
            raise ValueError(f"the archive's database is damaged: {status}")
        safety = create(cfg, True, cfg.dir("backups") / f"before-restore-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz") if cfg.db_path.exists() else None
        for suffix in ("", "-wal", "-shm"):
            Path(str(cfg.db_path) + suffix).unlink(missing_ok=True)
        shutil.move(staged / "castellan.db", cfg.db_path)
        for name in INCLUDE + (".env",):
            if (staged / name).exists():
                current = cfg.home / name
                shutil.rmtree(current) if current.is_dir() else current.unlink(missing_ok=True)
                shutil.move(staged / name, current)
    return safety


def export(cfg) -> str:
    """Everything except credentials, sessions and vectors, as JSON."""
    conn = sqlite3.connect(cfg.db_path)
    conn.row_factory = sqlite3.Row
    out = {}
    for table in ("conversations", "messages", "tasks", "task_events", "tool_calls", "routing_history", "memories", "skills", "jobs", "settings", "audit"):
        out[table] = [{k: r[k] for k in r.keys() if k != "embedding"} for r in conn.execute(f"SELECT * FROM {table}")]
    conn.close()
    return json.dumps(out, indent=1)
