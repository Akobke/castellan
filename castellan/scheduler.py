"""Persistent scheduler. Jobs run an agent task, a shell command, or a plain reminder."""
from __future__ import annotations

import asyncio
import datetime as dt
import re
import time
from zoneinfo import ZoneInfo

from croniter import croniter

from . import log
from .db import new_id
from .tools.host import run_shell

logger = log.get("scheduler")
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_duration(text: str) -> float:
    parts = re.findall(r"(\d+(?:\.\d+)?)\s*([smhdw])", text.lower())
    if not parts or re.sub(r"(\d+(?:\.\d+)?)\s*([smhdw])|\s", "", text.lower()):
        raise ValueError(f"cannot read duration '{text}'; use forms like 30m, 2h or 1d12h")
    return sum(float(n) * _UNITS[u] for n, u in parts)


def next_run(kind: str, spec: str, tz: str, after: float) -> float:
    zone = ZoneInfo(tz) if tz else dt.datetime.now().astimezone().tzinfo
    if kind == "cron":
        if not croniter.is_valid(spec):
            raise ValueError(f"invalid cron expression '{spec}'")
        return croniter(spec, dt.datetime.fromtimestamp(after, zone)).get_next(dt.datetime).timestamp()
    if kind == "interval":
        seconds = parse_duration(spec)
        if seconds < 30:
            raise ValueError("the shortest interval is 30s")
        return after + seconds
    if kind == "delay":
        return after + parse_duration(spec)
    if kind == "once":
        when = dt.datetime.fromisoformat(spec)
        return (when if when.tzinfo else when.replace(tzinfo=zone)).timestamp()
    raise ValueError("kind must be cron, interval, delay or once")


class Scheduler:
    def __init__(self, app):
        self.app, self.cfg, self.db = app, app.cfg, app.db
        self._running: set[asyncio.Task] = set()
        self._active: set[str] = set()

    def create(self, name: str, kind: str, spec: str, action: str, payload: str, condition: str = "", notify: str = "always",
               timezone: str = "", role: str = "general", model: str = "", expires_at: float | None = None,
               max_runs: int | None = None, actor: str = "owner") -> dict:
        if action not in ("task", "shell", "notify"):
            raise ValueError("action must be task, shell or notify")
        if notify not in ("always", "failure", "change", "never"):
            raise ValueError("notify must be always, failure, change or never")
        if not payload.strip():
            raise ValueError("payload is empty")
        if role not in self.cfg.agents:
            raise ValueError(f"unknown agent {role}")
        timezone = timezone or self.cfg.get("scheduler.timezone")
        first = next_run(kind, spec, timezone, time.time())
        if kind == "once" and first < time.time() - 60:
            raise ValueError("that time is in the past")
        ident = new_id("j")
        self.db.insert("jobs", id=ident, name=name or payload[:60], kind=kind, spec=spec, timezone=timezone, action=action,
                       payload=payload, condition=condition, notify=notify, role=role, model_pref=model, next_run=first,
                       expires_at=expires_at, max_runs=1 if kind in ("once", "delay") else max_runs, created=time.time())
        self.db.audit(actor, "job.create", f"{ident} {name} {kind} {spec} {action}: {payload[:500]}")
        return self.get(ident)

    def get(self, ident: str) -> dict:
        row = self.db.one("SELECT * FROM jobs WHERE id=?", (ident,))
        if not row:
            raise ValueError(f"no job {ident}")
        return row

    def listing(self) -> list[dict]:
        return self.db.all("SELECT * FROM jobs ORDER BY enabled DESC, next_run")

    def set_enabled(self, ident: str, enabled: bool) -> dict:
        job = self.get(ident)
        values = {"enabled": int(enabled)}
        if enabled and job["kind"] in ("cron", "interval"):
            values["next_run"] = next_run(job["kind"], job["spec"], job["timezone"], time.time())
        self.db.update("jobs", {"id": ident}, **values)
        return self.get(ident)

    def delete(self, ident: str, actor: str = "owner") -> None:
        self.get(ident)
        self.db.execute("DELETE FROM jobs WHERE id=?", (ident,))
        self.db.audit(actor, "job.delete", ident)

    async def tick(self) -> None:
        now = time.time()
        for job in self.db.all("SELECT * FROM jobs WHERE enabled=1 AND next_run<=? ORDER BY next_run", (now,)):
            if job["expires_at"] and now > job["expires_at"]:
                self.db.update("jobs", {"id": job["id"]}, enabled=0, last_status="expired")
                continue
            recurring = job["kind"] in ("cron", "interval")
            late = now - job["next_run"]
            # Advance before running, so a crash cannot replay the same slot forever.
            following = next_run(job["kind"], job["spec"], job["timezone"], now) if recurring else None
            count = job["run_count"] + 1
            done = not recurring or (job["max_runs"] and count >= job["max_runs"])
            self.db.update("jobs", {"id": job["id"]}, next_run=following, enabled=int(not done))
            if recurring and late > self.cfg.get("scheduler.missed_grace_s"):
                self.db.update("jobs", {"id": job["id"]}, last_status="skipped: missed while offline", enabled=1)
                log.event(logger, "missed run skipped", job=job["id"], late_s=int(late))
                continue
            if job["id"] in self._active:
                self.db.update("jobs", {"id": job["id"]}, last_status="skipped: previous run still active", enabled=1)
                continue
            self.db.update("jobs", {"id": job["id"]}, run_count=count, last_run=now)
            self.run_now(job)

    def run_now(self, job: dict) -> asyncio.Task:
        self._active.add(job["id"])
        task = asyncio.create_task(self._run(job))
        self._running.add(task)
        task.add_done_callback(lambda t: (self._running.discard(t), self._active.discard(job["id"])))
        return task

    async def _run(self, job: dict) -> None:
        log.event(logger, "job started", job=job["id"], job_name=job["name"], action=job["action"])
        status, output, notified = "ok", "", False
        try:
            if job["condition"]:
                code, output = await run_shell(job["condition"], self.cfg.workspace, 300)
                if code != 0:
                    self.db.update("jobs", {"id": job["id"]}, last_status="condition not met", last_output=log.redact(output)[-2000:])
                    return
            if job["action"] == "notify":
                self.app.notify(job["payload"], title=job["name"], event="scheduled")
                notified = True
            elif job["action"] == "shell":
                self.db.audit("scheduler", "shell", f"[{job['id']}] {job['payload']}")
                code, output = await run_shell(job["payload"], self.cfg.workspace, 3600)
                status = "ok" if code == 0 else f"failed (exit {code})"
            else:
                context = f"\n\nOutput of the condition check:\n{output[-4000:]}" if job["condition"] and output.strip() else ""
                task = self.app.orchestrator.submit(job["payload"] + context, kind="scheduled", title=job["name"], role=job["role"],
                                                    model=job["model_pref"], job_id=job["id"], priority=6)
                status, notified = f"task {task['id']}", True  # the task sends its own notification
        except Exception as exc:
            logger.exception("job %s failed", job["id"])
            status = f"error: {exc}"
        output = log.redact(output)[-4000:]
        changed = output != job["last_output"]
        self.db.update("jobs", {"id": job["id"]}, last_status=status[:300], last_output=output)
        failed = status.startswith(("failed", "error"))
        if not notified and (job["notify"] == "always" or (job["notify"] == "change" and (changed or failed))
                             or (job["notify"] == "failure" and failed)):
            self.app.notify(f"{status}\n```\n{output[-1500:] or '(no output)'}\n```", title=f"Job: {job['name']}", event="scheduled", severity="high" if failed else "normal")

    async def loop(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                logger.exception("scheduler tick failed")
            await asyncio.sleep(self.cfg.get("scheduler.tick_s"))

    async def stop(self) -> None:
        for task in list(self._running):
            task.cancel()
        await asyncio.gather(*self._running, return_exceptions=True)
