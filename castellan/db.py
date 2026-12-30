"""SQLite persistence.

One process owns the database. Statements are short, run under a lock, and use
WAL so the CLI can read and back up while the service is running. SQL stays in a
portable subset; the FTS5 index is the only SQLite-specific part and is only
touched by `memory.py`, which keeps a PostgreSQL port contained.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

MIGRATIONS: list[str] = [
    # 1: initial schema
    """
    CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated REAL NOT NULL);

    CREATE TABLE conversations (
      id TEXT PRIMARY KEY, channel TEXT NOT NULL, external_id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
      provider_session TEXT, session_model TEXT, session_synced INTEGER NOT NULL DEFAULT 0,
      created REAL NOT NULL, updated REAL NOT NULL, UNIQUE(channel, external_id));

    CREATE TABLE messages (
      id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
      role TEXT NOT NULL, content TEXT NOT NULL, attachments TEXT NOT NULL DEFAULT '[]',
      task_id TEXT, model TEXT, created REAL NOT NULL);
    CREATE INDEX messages_conv ON messages(conversation_id, id);

    CREATE TABLE tasks (
      id TEXT PRIMARY KEY, root_id TEXT NOT NULL, parent_id TEXT, kind TEXT NOT NULL, title TEXT NOT NULL,
      objective TEXT NOT NULL, state TEXT NOT NULL, wait_reason TEXT NOT NULL DEFAULT '', wake_at REAL,
      priority INTEGER NOT NULL DEFAULT 5, role TEXT NOT NULL DEFAULT 'general', category TEXT NOT NULL DEFAULT '',
      model_pref TEXT NOT NULL DEFAULT '', model_used TEXT NOT NULL DEFAULT '', depth INTEGER NOT NULL DEFAULT 0,
      attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 3, recoveries INTEGER NOT NULL DEFAULT 0,
      timeout_s REAL NOT NULL, active_s REAL NOT NULL DEFAULT 0, conversation_id TEXT, job_id TEXT,
      attachments TEXT NOT NULL DEFAULT '[]', plan TEXT NOT NULL DEFAULT '{}', result TEXT NOT NULL DEFAULT '',
      error TEXT NOT NULL DEFAULT '', verification TEXT NOT NULL DEFAULT '{}', question TEXT NOT NULL DEFAULT '',
      answer TEXT NOT NULL DEFAULT '', session_id TEXT, session_model TEXT,
      created REAL NOT NULL, started REAL, updated REAL NOT NULL, finished REAL);
    CREATE INDEX tasks_state ON tasks(state, priority);
    CREATE INDEX tasks_root ON tasks(root_id);
    CREATE INDEX tasks_created ON tasks(created);

    CREATE TABLE task_events (
      id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
      root_id TEXT NOT NULL, type TEXT NOT NULL, data TEXT NOT NULL, created REAL NOT NULL);
    CREATE INDEX task_events_task ON task_events(task_id, id);

    CREATE TABLE tool_calls (
      id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, root_id TEXT, agent TEXT NOT NULL DEFAULT '',
      tool TEXT NOT NULL, args TEXT NOT NULL, output TEXT NOT NULL DEFAULT '', ok INTEGER,
      duration_ms INTEGER, created REAL NOT NULL);
    CREATE INDEX tool_calls_task ON tool_calls(task_id, id);

    CREATE TABLE routing_history (
      id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, category TEXT NOT NULL, provider TEXT NOT NULL,
      model TEXT NOT NULL, reason TEXT NOT NULL, considered TEXT NOT NULL DEFAULT '[]', duration_ms INTEGER,
      ok INTEGER, error TEXT NOT NULL DEFAULT '', input_tokens INTEGER, output_tokens INTEGER,
      cost_usd REAL, billing TEXT NOT NULL, created REAL NOT NULL);
    CREATE INDEX routing_created ON routing_history(created);

    CREATE TABLE memories (
      id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, content TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '',
      importance REAL NOT NULL DEFAULT 0.5, trust TEXT NOT NULL DEFAULT 'owner', source_type TEXT NOT NULL DEFAULT '',
      source_id TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'active', superseded_by INTEGER,
      embedding BLOB, embed_model TEXT, access_count INTEGER NOT NULL DEFAULT 0, last_access REAL,
      created REAL NOT NULL, updated REAL NOT NULL);
    CREATE INDEX memories_status ON memories(status, kind);
    CREATE VIRTUAL TABLE memories_fts USING fts5(content, tags, content='memories', content_rowid='id', tokenize='porter unicode61');
    CREATE TRIGGER memories_ai AFTER INSERT ON memories BEGIN
      INSERT INTO memories_fts(rowid, content, tags) VALUES (new.id, new.content, new.tags); END;
    CREATE TRIGGER memories_ad AFTER DELETE ON memories BEGIN
      INSERT INTO memories_fts(memories_fts, rowid, content, tags) VALUES ('delete', old.id, old.content, old.tags); END;
    CREATE TRIGGER memories_au AFTER UPDATE OF content, tags ON memories BEGIN
      INSERT INTO memories_fts(memories_fts, rowid, content, tags) VALUES ('delete', old.id, old.content, old.tags);
      INSERT INTO memories_fts(rowid, content, tags) VALUES (new.id, new.content, new.tags); END;

    CREATE TABLE skills (
      name TEXT PRIMARY KEY, description TEXT NOT NULL, version INTEGER NOT NULL, enabled INTEGER NOT NULL,
      origin TEXT NOT NULL, source TEXT NOT NULL DEFAULT '', uses INTEGER NOT NULL DEFAULT 0, last_used REAL,
      created REAL NOT NULL, updated REAL NOT NULL);
    CREATE TABLE skill_versions (
      name TEXT NOT NULL, version INTEGER NOT NULL, note TEXT NOT NULL DEFAULT '', created REAL NOT NULL,
      PRIMARY KEY(name, version));

    CREATE TABLE jobs (
      id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, spec TEXT NOT NULL, timezone TEXT NOT NULL DEFAULT '',
      action TEXT NOT NULL, payload TEXT NOT NULL, condition TEXT NOT NULL DEFAULT '', notify TEXT NOT NULL DEFAULT 'always',
      role TEXT NOT NULL DEFAULT 'general', model_pref TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1,
      next_run REAL, expires_at REAL, max_runs INTEGER, run_count INTEGER NOT NULL DEFAULT 0, last_run REAL,
      last_status TEXT NOT NULL DEFAULT '', last_output TEXT NOT NULL DEFAULT '', created REAL NOT NULL);

    CREATE TABLE audit (
      id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
      created REAL NOT NULL);
    CREATE TABLE outbox (
      id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL, target TEXT NOT NULL DEFAULT '', payload TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
      created REAL NOT NULL, sent REAL);
    CREATE INDEX outbox_status ON outbox(status, id);
    CREATE TABLE web_sessions (token_hash TEXT PRIMARY KEY, created REAL NOT NULL, expires REAL NOT NULL, ip TEXT NOT NULL DEFAULT '');
    CREATE TABLE artifacts (
      id TEXT PRIMARY KEY, task_id TEXT, name TEXT NOT NULL, path TEXT NOT NULL, mime TEXT NOT NULL, created REAL NOT NULL);
    """,
]


def new_id(prefix: str = "") -> str:
    return prefix + secrets.token_hex(4)


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self._lock = threading.RLock()
        self._depth = 0
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=15)
        self.conn.row_factory = sqlite3.Row
        for pragma in ("journal_mode=WAL", "synchronous=NORMAL", "foreign_keys=ON", "busy_timeout=15000"):
            self.conn.execute(f"PRAGMA {pragma}")

    def migrate(self) -> int:
        """Apply pending migrations, each in its own transaction. Returns the schema version."""
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError(f"database schema v{version} is newer than this build (v{len(MIGRATIONS)})")
        for number in range(version + 1, len(MIGRATIONS) + 1):
            self.conn.executescript(f"BEGIN;{MIGRATIONS[number - 1]};PRAGMA user_version={number};COMMIT;")
        return len(MIGRATIONS)

    @contextmanager
    def tx(self):
        with self._lock:
            outer = self._depth == 0
            if outer:
                self.conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self
            except BaseException:
                self._depth -= 1
                if outer:
                    self.conn.execute("ROLLBACK")
                raise
            self._depth -= 1
            if outer:
                self.conn.execute("COMMIT")

    def execute(self, sql: str, params: Iterable = ()) -> int:
        with self._lock:
            return self.conn.execute(sql, tuple(params)).rowcount

    def all(self, sql: str, params: Iterable = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, tuple(params)).fetchall()]

    def one(self, sql: str, params: Iterable = ()) -> dict | None:
        with self._lock:
            row = self.conn.execute(sql, tuple(params)).fetchone()
        return dict(row) if row else None

    def scalar(self, sql: str, params: Iterable = ()) -> Any:
        with self._lock:
            row = self.conn.execute(sql, tuple(params)).fetchone()
        return row[0] if row else None

    # `values` keys are always literals in this codebase, never user input.
    def insert(self, table: str, **values: Any) -> int:
        columns = ", ".join(values)
        marks = ", ".join("?" * len(values))
        with self._lock:
            return self.conn.execute(
                f"INSERT INTO {table} ({columns}) VALUES ({marks})", [_encode(v) for v in values.values()]
            ).lastrowid

    def update(self, table: str, where: dict, **values: Any) -> int:
        sets = ", ".join(f"{k}=?" for k in values)
        cond = " AND ".join(f"{k}=?" for k in where)
        return self.execute(
            f"UPDATE {table} SET {sets} WHERE {cond}", [_encode(v) for v in values.values()] + list(where.values())
        )

    # Settings and audit are used everywhere, so they live here.
    def setting(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM settings WHERE key=?", (key,))
        return json.loads(row["value"]) if row else default

    def set_setting(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO settings(key, value, updated) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated=excluded.updated",
            (key, json.dumps(value), time.time()),
        )

    def audit(self, actor: str, action: str, detail: str = "") -> None:
        from .log import redact

        self.insert("audit", actor=actor, action=action, detail=redact(detail)[:4000], created=time.time())

    def close(self) -> None:
        with self._lock:
            self.conn.close()


def _encode(value: Any) -> Any:
    return json.dumps(value) if isinstance(value, (dict, list)) else value
