"""Where notifications go and when: routes per event, severity, quiet hours, the daily digest and reminders."""
from __future__ import annotations

import datetime as dt
import json
import time
from zoneinfo import ZoneInfo

from . import log
from .conversations import bullets
from .schema import SEVERITIES
from .surface import PLATFORMS

logger = log.get("notify")
OUTAGE = 86400  # after this long without a connection, important messages take another platform


class Notifier:
    def __init__(self, app):
        self.app, self.cfg, self.db = app, app.cfg, app.db

    def now(self) -> dt.datetime:
        zone = self.cfg.get("scheduler.timezone")
        return dt.datetime.now(ZoneInfo(zone)) if zone else dt.datetime.now().astimezone()

    def quiet_until(self) -> float:
        """End of the current quiet hours, or 0."""
        hours = self.cfg.get("notifications.quiet_hours")
        if not hours:
            return 0
        now = self.now()
        start, end = (dt.time.fromisoformat(p) for p in hours.split("-"))
        inside = start <= now.time() < end if start < end else now.time() >= start or now.time() < end
        if not inside or start == end:
            return 0
        until = now.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
        return (until if until > now else until + dt.timedelta(days=1)).timestamp()

    def send(self, text: str, title: str = "", event: str = "system", severity: str = "normal", conversation_id: str | None = None,
             task: dict | None = None, buttons: list | None = None, state: str = "") -> int:
        """Queue a notification for every configured target. Returns how many were queued."""
        text = log.redact(text)
        self.app.bus.publish("notification", title=title, text=text, event=event, severity=severity)
        if SEVERITIES.index(severity) < SEVERITIES.index(self.cfg.get("notifications.min_severity")):
            return 0
        conv = self.app.conversations.load(conversation_id or (task or {}).get("conversation_id"))
        targets: dict[tuple[str, str], None] = {}  # (platform, place); no platform means that queue() decides
        member = bool(task) and task["creator"] != "owner"
        for route in ["thread"] if member else self.cfg.get("notifications.routes").get(event, ["dm"]):
            if route == "thread":
                if conv and self.app.surfaces.owns(conv):
                    targets[(conv["channel"], conv["external_id"])] = None
                elif conv:
                    self.app.conversations.message(conv, "assistant", f"{title}\n{text}".strip(), author="agent")
                elif not member:
                    targets[("", "")] = None
            else:
                targets[("", "" if route == "dm" else route)] = None
        payload = {"text": text, "title": title, "task_id": task["id"] if task else "", "kind": "notice", "state": state or (task["state"] if task else ""),
                   "severity": severity, "buttons": buttons or []}
        hold = 0 if severity == "critical" else self.quiet_until()
        for channel, target in targets:
            extra = target.startswith("#") and (len(targets) > 1 or event == "decision")  # nothing is lost if this channel is missing
            self.queue(target, payload, not_before=hold, private=not member and not extra, channel=channel)
        return len(targets)

    def queue(self, target: str, payload: dict, not_before: float = 0, private: bool = True, channel: str = "", skip: str = "") -> None:
        """`private` messages that lose their place go to the owner. A member's message never does. Without a `channel` (the platform),
        '' goes to the owner's direct messages, on each platform chosen for them except `skip`, and '#name' to the server."""
        server = self.app.surfaces.channels().name
        places = [channel] if channel else self.direct() if not target else [server if server != "none" else next(iter(PLATFORMS))]
        now = time.time()
        for place in places:
            if place != skip:
                self.db.insert("outbox", channel=place, target=target, payload=payload, not_before=not_before, private=int(private), created=now)
        self.settle(drop=False)
        self.app.bus.publish("outbox")

    def direct(self) -> list[str]:
        """The platforms for the owner's direct messages. One that is not set up is replaced by one that is."""
        chosen, ready = self.cfg.get("notifications.direct_messages"), [s.name for s in self.app.surfaces if s.configured()]
        return [n for n in chosen if n in ready] or ready[:1] or chosen[:1]

    @staticmethod
    def important(row: dict) -> bool:
        """Approvals, questions, failures, results, files, and what is marked as high or critical."""
        payload = json.loads(row["payload"])
        return bool(row["private"]) and bool(payload["kind"] != "notice" or payload.get("buttons") or payload.get("severity") in ("high", "critical")
                                             or payload["state"] in ("completed", "failed"))

    def settle(self, drop: bool = True) -> int:
        """Nothing waits forever for a platform that is not set up: important messages go to the owner on another one, the rest is dropped.
        Messages for a platform that is only disconnected wait; after a day the important ones take another way too."""
        surfaces, dropped = self.app.surfaces, 0
        if not surfaces:
            return 0
        for channel in [r["channel"] for r in self.db.all("SELECT DISTINCT channel FROM outbox WHERE status='pending'")]:
            surface = surfaces.get(channel)
            missing = surface.name == "none" or not surface.configured()
            if not missing and surface.connected():
                continue
            ways = [n for n in dict.fromkeys([*self.direct(), *(s.name for s in surfaces)]) if n != channel and surfaces.get(n).configured()]
            if not missing:
                ways = [n for n in ways if surfaces.get(n).connected()]
                if not ways:
                    continue
            since = time.time() if missing else time.time() - OUTAGE
            for row in self.db.all("SELECT * FROM outbox WHERE channel=? AND status='pending' AND MAX(created, CASE WHEN ? THEN 0 ELSE not_before END)<=? ORDER BY id",
                                   (channel, int(missing), since)):
                if ways and self.important(row):
                    there = self.db.scalar("SELECT 1 FROM outbox WHERE channel=? AND target='' AND payload=? AND ABS(created-?)<5", (ways[0], row["payload"], row["created"]))
                    self.db.update("outbox", {"id": row["id"]}, **({"status": "dropped", "error": f"also sent through {ways[0]}"} if there else
                                                                  {"channel": ways[0], "target": "", "attempts": 0,
                                                                   "payload": {k: v for k, v in json.loads(row["payload"]).items() if k != "done"}}))
                elif missing and drop:
                    self.db.update("outbox", {"id": row["id"]}, status="dropped", error=f"{PLATFORMS.get(channel, (channel,))[0]} is not set up")
                    dropped += 1
        if dropped:
            log.event(logger, "messages dropped, their chat platform is not set up", count=dropped)
        return dropped

    # Digest
    def digest(self, hours: float = 24) -> str:
        since = time.time() - hours * 3600
        tasks = self.db.all("SELECT id, title, state, substr(error,1,150) error, finished FROM tasks WHERE parent_id IS NULL AND kind<>'chat' AND creator='owner' "
                            "AND (finished>=? OR state NOT IN ('completed','failed','cancelled')) ORDER BY finished", (since,))
        of = lambda *states: [t for t in tasks if t["state"] in states]  # noqa: E731
        out = []

        def section(name: str, lines: list[str]) -> None:
            if lines:
                more = [f"…and {len(lines) - 10} more"] if len(lines) > 10 else []
                out.append(f"**{name}**\n{bullets(lines[:10] + more)}")

        section("Completed", [f"{t['title']} (`{t['id']}`)" for t in of("completed")])
        section("Failed", [f"{t['title']} (`{t['id']}`): {t['error']}" for t in of("failed")])
        section("In progress", [f"{t['title']} (`{t['id']}`)" for t in of("planning", "running", "delegated", "pending")])
        section("Waiting", [f"{t['title']} (`{t['id']}`)" for t in of("waiting")])
        section("Needs your decision", [a["title"] for a in self.app.approvals.listing()])
        section("Decisions", [d["content"] for d in self.db.all("SELECT content FROM decisions WHERE created>=? ORDER BY id", (since,))])
        jobs = self.db.all("SELECT name, last_status FROM jobs WHERE last_run>=? ORDER BY last_run", (since,))
        section("Scheduled jobs", [f"{j['name']}: {j['last_status']}" for j in jobs])
        upcoming = self.db.all("SELECT name, next_run FROM jobs WHERE enabled=1 AND next_run<? ORDER BY next_run LIMIT 5", (time.time() + 86400,))
        section("Next 24 hours", [f"<t:{int(j['next_run'])}:t> {j['name']}" for j in upcoming])
        return "\n\n".join(out) or "Nothing happened and nothing is waiting."

    def maintain(self) -> None:
        """Send what is due: the digest and reminders about work that is stuck."""
        now, today = self.now(), self.now().date().isoformat()
        if self.cfg.get("digest.enabled") and self.db.setting("digest.sent") != today and now.strftime("%H:%M") >= self.cfg.get("digest.time"):
            self.db.set_setting("digest.sent", today)
            self.send(self.digest(), title=f"Digest for {now.strftime('%A, %d %B')}", event="digest")
        days = self.cfg.get("queue.stale_task_days")
        if days:
            reminded = set(self.db.setting("queue.reminded", []))
            stale = self.db.all("SELECT * FROM tasks WHERE state='waiting' AND wait_reason IN ('paused','question') AND parent_id IS NULL AND updated<?",
                                (time.time() - days * 86400,))
            for task in stale:
                if task["id"] not in reminded:
                    what = f"needs an answer: {task['question']}" if task["wait_reason"] == "question" else "is still paused"
                    self.send(f"\"{task['title']}\" (`{task['id']}`) {what}", title="Waiting for you", event="needs_input", task=task)
            if {t["id"] for t in stale} != reminded:
                self.db.set_setting("queue.reminded", [t["id"] for t in stale])
        week = now.strftime("%G-%V")
        if self.db.setting("cleanup.week") != week:
            self.db.set_setting("cleanup.week", week)
            if stale := self.app.conversations.stale():
                self.send("These conversations have been quiet for a while. Archive the ones you no longer need with `/archive`; their records stay.\n"
                          + bullets(f"{c['title'] or 'Untitled'} (`{c['id']}`)" for c in stale), title="Cleanup suggestions", event="discovery", severity="low")

    def pending(self) -> list[dict]:
        rows = self.db.all("SELECT * FROM outbox WHERE status='pending' ORDER BY id LIMIT 100")
        return [{**r, "payload": json.loads(r["payload"])} for r in rows]
