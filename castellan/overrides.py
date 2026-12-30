"""Settings per project, conversation, task and agent, and an explanation of which one applies.

Order, strongest first: security rules in code, settings the owner locked (overrides.locked), then the most specific
of task, agent file, conversation and project, then the owner's configuration files, then the built-in defaults.
"""
from __future__ import annotations

import json
import time

from .schema import OVERRIDABLE, SETTINGS, problem_with

AGENT_FILE = {"routing.default": "model", "limits.max_turns": "max_turns"}


class Overrides:
    def __init__(self, cfg, db):
        self.cfg, self.db = cfg, db

    def set(self, scope: str, path: str, value, actor: str, seconds: float | None = None) -> None:
        """Scope is project:<id>, conversation:<id> or task:<id>. None removes the override."""
        if path not in OVERRIDABLE:
            raise ValueError(f"{path} can only be set in the configuration files")
        if value is None:
            self.db.execute("DELETE FROM overrides WHERE scope=? AND path=?", (scope, path))
        else:
            if path in self.cfg.get("overrides.locked"):
                raise ValueError(f"the owner locked {path} in security/policies.yaml")
            if problem := problem_with(SETTINGS[path], value):
                raise ValueError(f"{path} {problem}")
            self.db.execute("INSERT OR REPLACE INTO overrides(scope, path, value, set_by, created, expires) VALUES(?,?,?,?,?,?)",
                            (scope, path, json.dumps(value), actor, time.time(), time.time() + seconds if seconds else None))
        self.db.audit(actor, "override.set", f"{scope} {path}={value}")

    def _lookup(self, scope: str, path: str) -> dict | None:
        row = self.db.one("SELECT * FROM overrides WHERE scope=? AND path=? AND (expires IS NULL OR expires>?)", (scope, path, time.time()))
        return {**row, "value": json.loads(row["value"])} if row else None

    def chain(self, path: str, task: dict | None = None, agent: str = "", conversation: dict | None = None) -> list[dict]:
        """Every level with its value, strongest first. The first entry that has a value applies."""
        levels: list[dict] = []

        def add(level: str, value, note: str = "") -> None:
            levels.append({"level": level, "value": value, "note": note})

        locked = path in self.cfg.get("overrides.locked")
        base = self.cfg.source(path)
        if locked:
            add("locked by the owner", self.cfg.get(path), base)
        else:
            root = task
            if task:
                if path == "routing.default" and task.get("model_pref"):
                    add("this task", task["model_pref"], task["id"])
                if path in AGENT_FILE:
                    value = self.cfg.agents.get(agent or task["role"], {}).get(AGENT_FILE[path])
                    if value:
                        add("agent file", value, f"agents/{agent or task['role']}.yaml")
                if task["root_id"] != task["id"]:
                    root = self.db.one("SELECT * FROM tasks WHERE id=?", (task["root_id"],)) or task
                    if path == "routing.default" and root["model_pref"]:
                        add("the main task", root["model_pref"], root["id"])
                if row := self._lookup(f"task:{root['id']}", path):
                    add("this task", row["value"], root["id"])
                if not conversation and root["conversation_id"]:
                    conversation = self.db.one("SELECT * FROM conversations WHERE id=?", (root["conversation_id"],))
            if conversation and (row := self._lookup(f"conversation:{conversation['id']}", path)):
                until = f" until {time.strftime('%F %R', time.localtime(row['expires']))}" if row["expires"] else ""
                add("this conversation" + until, row["value"], conversation["title"])
            project = (root or {}).get("project_id") or (conversation or {}).get("project_id")
            if project and (row := self._lookup(f"project:{project}", path)):
                add("the project", row["value"], project)
        add("your configuration" if base != "default" else "built-in default", self.cfg.get(path), base)
        return levels

    def get(self, path: str, task: dict | None = None, agent: str = "", conversation: dict | None = None):
        return self.chain(path, task, agent, conversation)[0]["value"]

    def listing(self) -> list[dict]:
        return [{**r, "value": json.loads(r["value"])} for r in self.db.all("SELECT * FROM overrides ORDER BY created DESC")]
