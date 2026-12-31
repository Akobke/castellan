"""Backup, restore and export. Archives leave out credentials unless asked."""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
import time
import zlib
from pathlib import Path

from . import log
from .config import CONFIG_MIGRATIONS, CONFIG_VERSION, ConfigError
from .db import MIGRATIONS, Database

FOLDERS = ("skills", "conversations", "projects", "members")  # inside the data folder
SECRETS = "secrets/castellan.env"


def _archive(target: Path, entries: list[tuple[Path, str]]) -> Path:
    part = target.with_suffix(".part")
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle, tarfile.open(fileobj=handle, mode="w:gz") as tar:
        for path, name in entries:
            if path.exists():
                tar.add(path, name)
    part.rename(target)
    return target


def create(cfg, include_secrets: bool = False, target: Path | None = None, include_artifacts: bool = False) -> Path:
    """A consistent archive of configuration and data, safe to take while the service runs."""
    target = target or cfg.dir("backups") / f"castellan-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
    with tempfile.TemporaryDirectory(dir=cfg.dir("run")) as tmp:
        copy = Path(tmp) / "castellan.db"
        source, dest = sqlite3.connect(cfg.db_path), sqlite3.connect(copy)
        with dest:
            source.backup(dest)
            dest.execute("DELETE FROM web_sessions")
        source.close()
        dest.close()
        names = [*FOLDERS, *(["artifacts"] if include_artifacts else []), *([SECRETS] if include_secrets else [])]
        return _archive(target, [(copy, "castellan.db"), (cfg.config_dir, "config"), *((cfg.home / n, n) for n in names)])


def open_database(cfg) -> Database:
    """Open the database and bring it to this version. Before it changes, everything is backed up: older versions cannot read a newer database."""
    db = Database(cfg.db_path)
    try:
        with open(cfg.dir("run") / "upgrade.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # a command and the service may start at the same time
            version = db.scalar("PRAGMA user_version")
            if 0 < version < len(MIGRATIONS):
                try:
                    target = create(cfg, target=cfg.dir("backups") / f"before-upgrade-from-v{version}-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz")
                except (OSError, sqlite3.Error, tarfile.TarError) as exc:
                    raise RuntimeError(f"the database needs an upgrade, but the backup before it failed, so nothing was changed: {exc}") from exc
                log.event(log.get("backup"), "backup before the database upgrade", file=target.name, version=version)
            db.migrate()
        cfg.db_path.chmod(0o600)
    except BaseException:
        db.close()
        raise
    return db


def verify(cfg, archive: Path) -> str:
    """Read the whole archive back and compare its database with the live one. Raises ValueError when it could not be restored."""
    from .verify import counts

    with tempfile.TemporaryDirectory(dir=cfg.dir("run")) as tmp:
        try:
            with tarfile.open(archive) as tar:
                names = set()
                for member in tar:  # reading every file also checks the compressed stream
                    names.add(member.name)
                    if member.isfile() and (handle := tar.extractfile(member)):
                        if member.name == "castellan.db":
                            with open(Path(tmp) / "castellan.db", "wb") as out:
                                shutil.copyfileobj(handle, out)
                        else:
                            while handle.read(1 << 20):
                                pass
        except (tarfile.TarError, OSError, EOFError, zlib.error) as exc:
            raise ValueError(f"the backup cannot be read back: {exc}") from exc
        if "castellan.db" not in names or "config/VERSION" not in names:
            raise ValueError("the backup is incomplete: the database or the configuration is missing")
        copy = Path(tmp) / "castellan.db"
        try:
            conn = sqlite3.connect(copy)
            state = conn.execute("PRAGMA integrity_check").fetchone()[0]
            conn.close()
            saved, live = counts(copy), counts(cfg.db_path)
        except sqlite3.Error as exc:
            raise ValueError(f"the backup's database cannot be read: {exc}") from exc
        if state != "ok" or any(saved[t] < 0.99 * live[t] - 50 for t in saved):  # a few messages may arrive while it is written
            raise ValueError(f"the backup's database is not complete (integrity: {state})")
    return ", ".join(f"{n} {t}" for t, n in saved.items())


def left_out(cfg, archive: Path) -> list[str]:
    """What the data folder holds and this archive does not."""
    with tarfile.open(archive) as tar:
        inside = {n.split("/")[0] for n in tar.getnames()}
    ignore = {"run", "backups", *(cfg.db_path.name + s for s in ("", "-wal", "-shm"))}
    return sorted(p.name + ("/" if p.is_dir() else "") for p in cfg.home.iterdir() if p.name not in inside | ignore)


def prune(cfg, keep: int) -> None:
    for old in sorted(cfg.dir("backups").glob("castellan-*.tar.gz"))[:-keep or None]:
        old.unlink()


def restore(cfg, archive: Path) -> Path | None:
    """Replace the current state with an archive. The service must be stopped. Returns a safety backup of the old state."""
    cfg.ensure_dirs()
    with tempfile.TemporaryDirectory(dir=cfg.dir("run")) as tmp:
        with tarfile.open(archive) as tar:
            tar.extractall(tmp, filter="data")
        staged = Path(tmp)
        if not (staged / "castellan.db").is_file():
            raise ValueError("this is not a full backup; use `castellan config import` for a configuration export")
        check = sqlite3.connect(staged / "castellan.db")
        status = check.execute("PRAGMA integrity_check").fetchone()[0]
        check.close()
        if status != "ok":
            raise ValueError(f"the archive's database is damaged: {status}")
        safety = create(cfg, True, cfg.dir("backups") / f"before-restore-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz", True) if cfg.db_path.exists() else None
        for suffix in ("", "-wal", "-shm"):
            Path(str(cfg.db_path) + suffix).unlink(missing_ok=True)
        shutil.move(staged / "castellan.db", cfg.db_path)
        for name, current in (*((n, cfg.home / n) for n in (*FOLDERS, "artifacts", SECRETS)), ("config", cfg.config_dir)):
            if (staged / name).exists():
                shutil.rmtree(current) if current.is_dir() else current.unlink(missing_ok=True)
                current.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(staged / name, current)
    return safety


# Configuration only. The files never contain credentials: the parser refuses text that looks like one.
def export_config(cfg, target: Path | None = None) -> Path:
    return _archive(target or cfg.dir("backups") / f"config-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz", [(cfg.config_dir, "config")])


def import_config(cfg, archive: Path, actor: str) -> list[str]:
    """Apply an exported configuration: all files or, if one is invalid, none. The replaced versions stay in the history."""
    with tempfile.TemporaryDirectory(dir=cfg.dir("run")) as tmp:
        with tarfile.open(archive) as tar:
            tar.extractall(tmp, filter="data")
        folder = Path(tmp) / "config"
        if not folder.is_dir():
            raise ValueError("the archive contains no configuration")
        version = int((folder / "VERSION").read_text().strip()) if (folder / "VERSION").exists() else CONFIG_VERSION
        if version > CONFIG_VERSION:
            raise ValueError("the archive was made by a newer release")
        for number in range(version + 1, CONFIG_VERSION + 1):
            CONFIG_MIGRATIONS[number](folder)
        texts = {}
        for path in folder.rglob("*"):
            name = path.relative_to(folder).as_posix()
            if path.is_file() and not path.is_symlink() and name != "VERSION":
                try:
                    cfg.path(name)
                except ValueError:
                    continue
                texts[name] = path.read_text()
    if not texts:
        raise ConfigError([{"file": "archive", "message": "no known configuration files"}])
    return cfg.save_all(texts, actor)


def export(cfg) -> str:
    """Everything except credentials, sessions and vectors, as JSON."""
    conn = sqlite3.connect(cfg.db_path)
    conn.row_factory = sqlite3.Row
    out = {}
    for table in ("projects", "conversations", "messages", "decisions", "bookmarks", "tasks", "task_events", "tool_calls", "routing_history", "memories", "skills",
                  "jobs", "approvals", "overrides", "settings", "audit"):
        out[table] = [{k: r[k] for k in r.keys() if k != "embedding"} for r in conn.execute(f"SELECT * FROM {table}")]
    conn.close()
    return json.dumps(out, indent=1)
