"""Decisions only the owner can make. They come from buttons, the dashboard or the command line, never from a model."""
from __future__ import annotations

import inspect
import json
import time
from typing import Any, Callable

from . import log
from .access import Principal
from .db import new_id

logger = log.get("approvals")


class Approvals:
    def __init__(self, app):
        self.app, self.cfg, self.db = app, app.cfg, app.db
        self._handlers: dict[str, Callable[..., Any]] = {}

    def on(self, kind: str, handler: Callable[..., Any]) -> None:
        """`handler(payload, actor)` runs after approval and returns a sentence about the outcome."""
        self._handlers[kind] = handler

    def needed(self, kind: str) -> bool:
        return kind in self.cfg.get("approvals.required")

    def request(self, kind: str, title: str, detail: str, payload: dict, requested_by: str, task: dict | None = None) -> dict:
        if kind not in self._handlers:
            raise ValueError(f"unknown approval {kind}")
        same = self.db.one("SELECT id FROM approvals WHERE kind=? AND payload=? AND state='pending'", (kind, json.dumps(payload)))
        if same:
            return self.get(same["id"])
        ident = new_id("p")
        self.db.insert("approvals", id=ident, kind=kind, title=title, detail=log.redact(detail), payload=payload, requested_by=requested_by,
                       task_id=task["id"] if task else None, created=time.time())
        self.db.audit(requested_by, "approval.request", f"{ident} {kind}: {title}")
        self.app.notify(detail, title=f"Approval needed: {title}", event="approval", severity="high", task=task,
                        buttons=[{"label": "Approve", "id": f"approval:{ident}:yes", "style": "success"},
                                 {"label": "Decline", "id": f"approval:{ident}:no", "style": "danger"}])
        self.app.bus.publish("approval", id=ident)
        return self.get(ident)

    def get(self, ident: str) -> dict:
        row = self.db.one("SELECT * FROM approvals WHERE id=?", (ident,))
        if not row:
            raise ValueError(f"no approval {ident}")
        return {**row, "payload": json.loads(row["payload"])}

    def listing(self, state: str = "pending") -> list[dict]:
        where, args = ("WHERE state=?", (state,)) if state else ("", ())
        return [{**r, "payload": json.loads(r["payload"])} for r in self.db.all(f"SELECT * FROM approvals {where} ORDER BY created DESC LIMIT 100", args)]

    async def decide(self, ident: str, approve: bool, who: Principal, actor: str) -> str:
        self.app.access.require_owner(who, "decide on approvals")
        row = self.get(ident)
        # The state change is the lock: a second click or a second interface finds nothing to update.
        if not self.db.execute("UPDATE approvals SET state=?, decided_by=?, decided=? WHERE id=? AND state='pending'",
                               ("approved" if approve else "declined", actor, time.time(), ident)):
            return f"Already {row['state']}."
        self.db.audit(actor, f"approval.{'approve' if approve else 'decline'}", f"{ident} {row['kind']}")
        text = "Declined. Nothing was changed."
        if approve:
            try:
                text = self._handlers[row["kind"]](row["payload"], actor)
                text = await text if inspect.isawaitable(text) else text
            except Exception as exc:
                logger.warning("approved action failed", exc_info=True)
                text = f"Approved, but it failed: {exc}"
        self.db.update("approvals", {"id": ident}, outcome=log.redact(str(text))[:1000])
        self.app.bus.publish("approval", id=ident)
        return str(text)

    def expire(self) -> int:
        return self.db.execute("UPDATE approvals SET state='expired', decided=? WHERE state='pending' AND created<?",
                               (time.time(), time.time() - self.cfg.get("approvals.expire_hours") * 3600))
