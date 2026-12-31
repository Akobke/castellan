"""Heartbeat: cheap deterministic checks often, a model wake-up rarely and within a budget."""
from __future__ import annotations

import asyncio
import datetime as dt
import re
import time

import psutil

from . import backup, log

logger = log.get("heartbeat")

def standing_orders(text: str) -> str:
    """The file without comments and headings; empty means there is nothing to do."""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    keep = [ln for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
    return "\n".join(keep)


class Heartbeat:
    def __init__(self, app):
        self.app, self.cfg, self.db = app, app.cfg, app.db
        self.last: dict = {}
        self._provider_ok: dict[str, bool] = {}
        self._alerts: dict[str, float] = {}

    @property
    def file(self):
        return self.cfg.path("tasks/standing-instructions.md")

    def _alert(self, key: str, active: bool, message: str) -> None:
        """Notify once when a condition starts; stay quiet until it clears and returns (or 24 hours pass)."""
        if not active:
            self._alerts.pop(key, None)
        elif time.time() - self._alerts.get(key, 0) > 86400:
            self._alerts[key] = time.time()
            self.app.notify(message, title="Host", severity="high")

    async def beat(self, force_wake: bool = False) -> dict:
        report: dict = {"at": time.time()}
        health = await self.app.router.health_all(fresh=True)
        report["providers"] = {n: h.ok for n, h in health.items()}
        for name, state in health.items():
            if state.kind in ("disabled", "rate_limited") or name == "local":  # limits are reported by the queue
                continue
            before = self._provider_ok.get(name)
            if state.ok and name in ("claude", "chatgpt"):
                self.db.set_setting(f"signin.known.{name}", True)
                self.db.set_setting(f"signin.asked.{name}", None)
            if not state.ok and self.app.signin.prompt(name, state.kind):
                pass  # the owner was asked to sign in
            elif before is True and not state.ok:
                self.app.notify(f"{name} became unavailable: {state.detail}", title="Provider", event="provider")
            elif before is False and state.ok:
                self.app.notify(f"{name} is available again.", title="Provider", event="provider")
                report["woken"] = self.app.orchestrator.wake_waiting(("auth", "credentials", "rate_limited", "unavailable", "network", "billing", "capability"))
            self._provider_ok[name] = state.ok

        disk, memory = psutil.disk_usage(str(self.cfg.home)).percent, psutil.virtual_memory().percent
        report.update(disk=disk, memory=memory)
        self._alert("disk", disk >= self.cfg.get("heartbeat.disk_alert_percent"), f"Disk is {disk:.0f}% full.")
        self._alert("memory", memory >= self.cfg.get("heartbeat.memory_alert_percent"), f"Memory is {memory:.0f}% used.")
        await self.app.browser.close_idle()

        self.db.execute("DELETE FROM overrides WHERE expires<?", (time.time(),))
        today = dt.date.today().isoformat()
        if self.db.setting("heartbeat.daily") != today and dt.datetime.now().hour >= self.cfg.get("heartbeat.consolidate_hour"):
            self.db.set_setting("heartbeat.daily", today)
            report["daily"] = await self.daily()
        report["wake"] = await self._maybe_wake(force_wake)
        self.last = report
        self.db.set_setting("heartbeat.last", report)
        self.app.bus.publish("heartbeat", **report)
        return report

    async def daily(self) -> dict:
        report: dict = {}
        for name, step in (("memory", self.app.memory.consolidate), ("backup", self._backup), ("skills", self._propose_skills), ("held_skills", self._tidy_skills),
                           ("retention", self._retention)):
            try:
                report[name] = await step()
            except Exception as exc:
                logger.exception("daily step %s failed", name)
                report[name] = f"failed: {exc}"
        return report

    async def _backup(self) -> str:
        path = await asyncio.to_thread(backup.create, self.cfg)
        backup.prune(self.cfg, self.cfg.get("heartbeat.backup_keep"))
        return str(path)

    async def _tidy_skills(self) -> int:
        return self.app.learning.tidy()

    async def _propose_skills(self) -> int:
        groups = self.app.memory.recurring_workflows()[:1]  # one per day keeps this cheap
        for group in groups:
            episodes = "\n\n".join(g["content"] for g in group[:5])
            task = self.app.orchestrator.submit(
                "You have completed similar work several times. If the procedure is stable, turn it into one reusable skill with "
                "save_skill: clear instructions, supporting scripts where they help, and scripts/test.sh that checks it without "
                f"side effects. If the tasks only look alike, say so and create nothing.\n\nPast episodes:\n\n{episodes}",
                kind="maintenance", title="Turn a repeated workflow into a skill", role="developer", priority=8)
            if any(g["trust"] == "external" for g in group):
                self.app.orchestrator.set(task, tainted=1)  # so that the owner sees the skill first
            self.app.memory.mark_skilled([g["id"] for g in group])
        return len(groups)

    async def _retention(self) -> dict:
        now, removed = time.time(), {}
        for table, key in (("task_events", "events_days"), ("tool_calls", "tool_calls_days"), ("routing_history", "tool_calls_days")):
            days = self.cfg.get(f"retention.{key}")
            # Metered rows feed the monthly budget, so never drop them before the month is over.
            floor = max(days, 32) if table == "routing_history" else days
            removed[table] = self.db.execute(f"DELETE FROM {table} WHERE created<?", (now - floor * 86400,))
        removed["outbox"] = self.db.execute("DELETE FROM outbox WHERE status<>'pending' AND created<?", (now - 14 * 86400,))
        self.db.execute("DELETE FROM web_sessions WHERE expires<?", (now,))
        cutoff, files = now - self.cfg.get("retention.artifacts_days") * 86400, 0
        for path in self.cfg.dir("artifacts").rglob("*"):  # project and member files live elsewhere and stay
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
                files += 1
        self.db.execute("DELETE FROM artifacts WHERE created<? AND project_id IS NULL AND path LIKE ?", (cutoff, f"{self.cfg.dir('artifacts')}%"))
        removed["artifact_files"] = files
        return removed

    async def _maybe_wake(self, force: bool) -> str:
        orders = standing_orders(self.cfg.read("tasks/standing-instructions.md"))
        if not orders:
            return "no standing instructions"
        now, state = time.time(), self.db.setting("heartbeat.wakes", {})
        today = dt.date.today().isoformat()
        count = state.get("count", 0) if state.get("day") == today else 0
        if not force and now - state.get("last", 0) < self.cfg.get("heartbeat.wake_interval_s"):
            return "not due"
        if count >= self.cfg.get("heartbeat.max_wakes_per_day"):
            return "daily wake budget used"
        self.db.set_setting("heartbeat.wakes", {"day": today, "count": count + 1, "last": now})
        task = self.app.orchestrator.submit(
            "This is a scheduled wake-up. Follow the owner's standing instructions below. Act only where something needs it. "
            f"If nothing does, reply with exactly NOTHING.\n\n{orders}",
            kind="heartbeat", title="Heartbeat check", priority=7)
        return f"task {task['id']}"

    async def loop(self) -> None:
        await asyncio.sleep(5)
        while True:
            if self.cfg.get("heartbeat.enabled"):
                try:
                    await self.beat()
                except Exception:
                    logger.exception("heartbeat failed")
            await asyncio.sleep(max(30, self.cfg.get("heartbeat.interval_s")))
