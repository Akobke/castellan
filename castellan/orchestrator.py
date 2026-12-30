"""Task state machine and execution: plan, run, verify, retry, delegate, recover.

    pending -> planning -> running <-> delegated
                  |           |-> waiting -> pending   (limits, retries, pause, question)
                  |           '-> completed | failed
                  '-> any state can become cancelled

Everything needed to continue lives in the database, so a crash or reboot loses at
most the step in progress.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import mimetypes
import time
from pathlib import Path

import psutil

from . import log
from .agents import ROLES, preamble, role_config, system_prompt
from .db import new_id
from .providers.base import VISION, AgentRequest, AgentResult, ProviderError
from .routing import classify
from .tools.registry import RunContext, ToolSession

logger = log.get("orchestrator")

STATES = ("pending", "planning", "running", "waiting", "delegated", "completed", "failed", "cancelled")
FINAL = ("completed", "failed", "cancelled")
LIVE = ("planning", "running", "delegated")
READS_OUTSIDE = "('WebSearch','WebFetch','web_fetch','web_search','browser')"

PLAN_SCHEMA = {"type": "object", "required": ["title", "steps", "success_criteria"], "properties": {
    "title": {"type": "string"}, "steps": {"type": "array", "items": {"type": "string"}},
    "success_criteria": {"type": "array", "items": {"type": "string"}}}}
VERDICT_SCHEMA = {"type": "object", "required": ["achieved", "evidence", "gaps"], "properties": {
    "achieved": {"type": "boolean"}, "evidence": {"type": "array", "items": {"type": "string"}},
    "gaps": {"type": "array", "items": {"type": "string"}}}}


class Slots:
    """Limits concurrent agents. A parent gives up its slot while it waits for children, so nesting cannot deadlock."""

    def __init__(self, limit):
        self._limit, self.used = limit, 0
        self._cond = asyncio.Condition()

    async def acquire(self) -> None:
        async with self._cond:
            await self._cond.wait_for(lambda: self.used < self._limit())
            self.used += 1

    async def release(self) -> None:
        async with self._cond:
            self.used -= 1
            self._cond.notify_all()


class Orchestrator:
    def __init__(self, app):
        self.app, self.cfg, self.db, self.bus = app, app.cfg, app.db, app.bus
        self.slots = Slots(lambda: max(1, self.cfg.get("limits.max_concurrent_agents")))
        self._active: dict[str, asyncio.Task] = {}
        self._intent: dict[str, str] = {}  # why a running task is being cancelled
        self._wake = asyncio.Event()
        self._stopping = False
        self._memory_hold = False

    # Task records
    def get(self, task_id: str) -> dict:
        row = self.db.one("SELECT * FROM tasks WHERE id=?", (task_id,))
        if not row:
            raise ValueError(f"no task {task_id}")
        for key in ("plan", "verification", "attachments"):
            row[key] = json.loads(row[key])
        return row

    def listing(self, states: tuple[str, ...] = (), kinds: tuple[str, ...] = (), limit: int = 50, offset: int = 0) -> list[dict]:
        where, args = ["1=1"], []
        for column, values in (("state", states), ("kind", kinds)):
            if values:
                where.append(f"{column} IN ({','.join('?' * len(values))})")
                args += values
        return self.db.all("SELECT id, root_id, parent_id, kind, title, state, wait_reason, wake_at, priority, role, model_used, depth, "
                           "attempts, error, question, created, started, updated, finished, active_s FROM tasks "
                           f"WHERE {' AND '.join(where)} ORDER BY created DESC LIMIT ? OFFSET ?", args + [limit, offset])

    def event(self, task: dict, type_: str, **data) -> None:
        self.db.insert("task_events", task_id=task["id"], root_id=task["root_id"], type=type_,
                       data=log.redact(json.dumps(data, default=str)), created=time.time())

    def set(self, task: dict, **values) -> None:
        """Update the row and the in-memory dict together; announce state changes."""
        changed = "state" in values and values["state"] != task.get("state")
        self.db.update("tasks", {"id": task["id"]}, updated=time.time(), **values)
        task.update(values)
        if changed:
            detail = {k: values[k] for k in ("wait_reason", "error") if values.get(k)}
            self.event(task, "state", state=values["state"], **detail)
            log.event(logger, "task state", state=values["state"], id=task["id"], kind=task["kind"], **detail)
            self.bus.publish("task.state", task_id=task["id"], parent_id=task["parent_id"], state=values["state"], title=task["title"], kind=task["kind"])

    def submit(self, objective: str, kind: str = "task", title: str = "", role: str = "", model: str = "", priority: int = 5,
               conversation_id: str | None = None, job_id: str | None = None, attachments: list | None = None,
               parent: dict | None = None, timeout_s: float | None = None) -> dict:
        if not objective.strip():
            raise ValueError("the objective is empty")
        ident, now = new_id("t"), time.time()
        role = role or ("chat" if kind == "chat" else "general")
        if role not in ROLES:
            raise ValueError(f"unknown role {role}; choose from {', '.join(ROLES)}")
        chat = kind == "chat"
        self.db.insert(
            "tasks", id=ident, root_id=parent["root_id"] if parent else ident, parent_id=parent["id"] if parent else None, kind=kind,
            title=(title or objective.strip().splitlines()[0])[:120], objective=objective, state="pending", priority=1 if chat else priority,
            role=role, model_pref=model, depth=parent["depth"] + 1 if parent else 0,
            max_attempts=self.cfg.get("limits.max_attempts"), conversation_id=conversation_id, job_id=job_id,
            timeout_s=timeout_s or self.cfg.get("limits.chat_timeout_s" if chat else "limits.task_timeout_s"),
            attachments=attachments or [], created=now, updated=now)
        task = self.get(ident)
        self.event(task, "created", kind=kind)
        self.bus.publish("task.state", task_id=ident, parent_id=task["parent_id"], state="pending", title=task["title"], kind=kind)
        self._wake.set()
        return task

    # Control
    def cancel(self, task_id: str, actor: str = "owner") -> dict:
        task = self.get(task_id)
        if task["state"] in FINAL:
            return task
        self.db.audit(actor, "task.cancel", task_id)
        if task_id in self._active:
            self._intent[task_id] = "cancel"
            self._active[task_id].cancel()
        else:
            self.set(task, state="cancelled", finished=time.time(), wait_reason="")
        return self.get(task_id)

    def pause(self, task_id: str, actor: str = "owner") -> dict:
        task = self.get(task_id)
        if task["state"] in FINAL or task["parent_id"]:
            raise ValueError("only unfinished top-level tasks can be paused")
        self.db.audit(actor, "task.pause", task_id)
        if task_id in self._active:
            self._intent[task_id] = "pause"
            self._active[task_id].cancel()
        else:
            self.set(task, state="waiting", wait_reason="paused", wake_at=None)
        return self.get(task_id)

    def resume(self, task_id: str, actor: str = "owner") -> dict:
        task = self.get(task_id)
        if task["state"] in ("failed", "cancelled") and not task["parent_id"]:
            self.set(task, state="pending", wait_reason="", wake_at=None, attempts=0, recoveries=0, active_s=0, error="", finished=None)
        elif task["state"] == "waiting" and task["wait_reason"] != "question":
            self.set(task, state="pending", wait_reason="", wake_at=None)
        elif task["state"] == "waiting":
            raise ValueError("this task is waiting for an answer to its question")
        else:
            raise ValueError(f"cannot resume a task that is {task['state']}")
        self.db.audit(actor, "task.resume", task_id)
        self._wake.set()
        return self.get(task_id)

    def answer(self, task_id: str, text: str, actor: str = "owner") -> dict:
        task = self.get(task_id)
        if task["state"] != "waiting" or task["wait_reason"] != "question":
            raise ValueError("this task is not waiting for an answer")
        self.db.audit(actor, "task.answer", task_id)
        self.event(task, "answer", text=text)
        self.set(task, answer=text, state="pending", wait_reason="", wake_at=None)
        self._wake.set()
        return self.get(task_id)

    def wake_waiting(self, reasons: tuple[str, ...]) -> int:
        marks = ",".join("?" * len(reasons))
        count = self.db.execute(f"UPDATE tasks SET wake_at=? WHERE state='waiting' AND wait_reason IN ({marks})", (time.time(), *reasons))
        self._wake.set()
        return count

    # Lifecycle
    def recover(self) -> int:
        """Put work that was interrupted by a crash or restart back in the queue."""
        count = 0
        for row in self.db.all(f"SELECT id FROM tasks WHERE state IN ({','.join('?' * len(LIVE))}) ORDER BY depth DESC", LIVE):
            task = self.get(row["id"])
            if task["parent_id"]:
                self.set(task, state="cancelled", error="interrupted by a restart", finished=time.time())
            elif task["recoveries"] >= 5:
                self.set(task, state="failed", error="interrupted 5 times; stopped to avoid a crash loop", finished=time.time())
                self.app.notify(f"Task {task['id']} was interrupted 5 times and was stopped: {task['title']}", title="Task failed")
            else:
                self.event(task, "recovered", from_state=task["state"])
                self.set(task, state="pending", recoveries=task["recoveries"] + 1)
                count += 1
        self.db.execute("UPDATE tasks SET state='cancelled', error='interrupted by a restart' WHERE state='pending' AND parent_id IS NOT NULL")
        return count

    async def loop(self) -> None:
        while not self._stopping:
            try:
                self._dispatch()
            except Exception:
                logger.exception("dispatch failed")
            self._wake.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), 2)

    def _dispatch(self) -> None:
        now = time.time()
        for row in self.db.all("SELECT id FROM tasks WHERE state='waiting' AND wake_at IS NOT NULL AND wake_at<=?", (now,)):
            self.set(self.get(row["id"]), state="pending", wait_reason="", wake_at=None)
        running = [self.get(i) for i in self._active]
        chats = [t for t in running if t["kind"] == "chat"]
        busy = {t["conversation_id"] for t in chats}
        tasks = [t for t in running if t["kind"] != "chat" and not t["parent_id"]]
        low_memory = psutil.virtual_memory().available < self.cfg.get("limits.min_free_memory_mb") * 1048576
        if low_memory and not self._memory_hold:
            log.event(logger, "holding new tasks: free memory is low")
        self._memory_hold = low_memory
        room = {True: self.cfg.get("limits.max_concurrent_chats") - len(chats), False: self.cfg.get("limits.max_concurrent_tasks") - len(tasks)}
        for row in self.db.all("SELECT id, kind, conversation_id FROM tasks WHERE state='pending' AND parent_id IS NULL ORDER BY priority, created"):
            chat = row["kind"] == "chat"
            if row["id"] in self._active or room[chat] <= 0 or (chat and row["conversation_id"] in busy) or (not chat and low_memory):
                continue
            room[chat] -= 1
            if chat:
                busy.add(row["conversation_id"])
            self._start(self.get(row["id"]))

    def _start(self, task: dict) -> None:
        handle = asyncio.create_task(self._run(task))
        self._active[task["id"]] = handle
        handle.add_done_callback(lambda _: (self._active.pop(task["id"], None), self._intent.pop(task["id"], None), self._wake.set()))

    async def stop(self) -> None:
        """Interrupt running work. It stays in a live state and `recover` picks it up on the next start."""
        self._stopping = True
        self._wake.set()
        handles = list(self._active.values())
        for handle in handles:
            handle.cancel()
        await asyncio.gather(*handles, return_exceptions=True)

    # Running one task
    async def _run(self, task: dict) -> None:
        log.task_var.set(task["id"])
        log.root_var.set(task["root_id"])
        started = time.time()
        if not task["started"]:
            self.set(task, started=started)
        chat = task["kind"] == "chat"
        try:
            if not chat:
                await self.slots.acquire()
            try:
                async with asyncio.timeout(max(task["timeout_s"] - task["active_s"], 1)):
                    await (self._chat(task) if chat else self._objective(task))
            finally:
                if not chat:
                    await asyncio.shield(self.slots.release())
        except asyncio.CancelledError:
            intent = self._intent.get(task["id"])
            if intent == "cancel":
                self.set(task, state="cancelled", finished=time.time(), error="cancelled by the owner")
                if chat:
                    self.app.reply(task, "Cancelled.", store=False)
            elif intent == "pause":
                self.set(task, state="waiting", wait_reason="paused", wake_at=None)
            # Otherwise the app is shutting down: leave the live state for recover().
        except TimeoutError:
            self._fail(task, f"timed out after {task['timeout_s'] / 60:.0f} minutes of work")
        except ProviderError as exc:
            self._provider_problem(task, exc)
        except Exception as exc:
            logger.exception("task %s crashed", task["id"])
            self._retry(task, f"{type(exc).__name__}: {exc}")
        finally:
            self.set(task, active_s=task["active_s"] + time.time() - started)

    def _provider_problem(self, task: dict, exc: ProviderError) -> None:
        if task["kind"] == "chat":
            return self._fail(task, str(exc))
        if exc.kind in ("rate_limited", "auth", "billing"):
            # Not the task's fault, so it does not use up an attempt.
            wake = exc.reset_at + 30 if exc.reset_at else time.time() + (900 if exc.kind == "rate_limited" else 1800)
            self.set(task, state="waiting", wait_reason=exc.kind, wake_at=wake, error=str(exc)[:500])
            if exc.kind != "rate_limited":
                self.app.alert_once(f"provider:{exc.kind}", f"Work is waiting because a model provider needs attention: {exc}")
        elif exc.kind == "capability":
            self._fail(task, str(exc))
        else:
            self._retry(task, str(exc))

    def _retry(self, task: dict, error: str) -> None:
        attempts = task["attempts"] + 1
        if task["kind"] == "chat" or attempts >= task["max_attempts"]:
            self.set(task, attempts=attempts)
            return self._fail(task, error)
        delay = self.cfg.get("limits.retry_backoff_s") * 4 ** (attempts - 1)
        self.set(task, attempts=attempts, state="waiting", wait_reason="retry", wake_at=time.time() + delay, error=error[:500])

    def _fail(self, task: dict, error: str) -> None:
        self.set(task, state="failed", error=log.redact(error)[:2000], finished=time.time())
        self._announce(task, f"Failed: {task['error']}")

    # Agent runs
    def tools_for(self, role: str, task: dict) -> list:
        groups = list(role_config(self.cfg, role)["tools"])
        if task["depth"] >= self.cfg.get("limits.max_delegation_depth") and "delegate" in groups:
            groups.remove("delegate")
        return self.app.registry.select(groups)

    async def agent(self, task: dict, role: str, prompt: str, category: str, *, history: list[dict] = (), schema: dict | None = None,
                    session: str | None = None, resumed: str = "", tools: bool = True, stream: bool = False,
                    requires: set[str] | None = None, wait: bool | None = None) -> tuple[AgentResult, str, RunContext]:
        """Run one agent to completion. Returns (result, model ref, run context)."""
        ctx = RunContext(self.app, task, role, agent=role)
        selected = self.tools_for(role, task) if tools else []
        session_tools = ToolSession(ctx, selected) if selected else None

        def on_event(kind: str, data) -> None:
            if kind == "session" and role != "verifier":
                self.set(task, session_id=data)
            elif kind == "delta" and stream:
                self.bus.publish("chat.delta", task_id=task["id"], conversation_id=task["conversation_id"], text=data)
            elif kind == "message_end":
                if stream:
                    self.bus.publish("chat.message", task_id=task["id"], conversation_id=task["conversation_id"], text=data)
                elif data.strip():
                    self.bus.publish("task.note", task_id=task["id"], agent=role, text=data[:400])
            elif kind == "retry":
                self.event(task, "provider_retry", **data)

        request = AgentRequest(
            system=system_prompt(self.app, role, role_config(self.cfg, role)["tools"] if tools else []),
            messages=[*history, {"role": "user", "content": prompt}], tools=session_tools, schema=schema, session_id=session,
            prompt_if_resumed=resumed or prompt, max_turns=self.cfg.get("limits.max_turns"), on_event=on_event)
        prefer = task["model_pref"] or role_config(self.cfg, role).get("model", "")
        if wait is None:
            wait = bool(self.cfg.get("routing.tasks_wait_for_primary")) and task["kind"] != "chat"
        try:
            result, choice = await self.app.router.run(category, request, prefer, requires=requires, wait_for_primary=wait)
        finally:
            if session_tools:
                await session_tools.close()
        if role != "verifier":
            self.set(task, model_used=choice.model.ref, session_id=result.session_id if choice.model.provider == "claude" else task["session_id"])
        self.event(task, "agent_run", role=role, model=choice.model.ref, reason=choice.reason)
        return result, choice.model.ref, ctx

    def _history_note(self, task: dict) -> str:
        """What already happened, for a run that continues after an interruption."""
        rows = self.db.all("SELECT tool, args, ok, substr(output,1,200) output FROM tool_calls WHERE root_id=? ORDER BY id DESC LIMIT 25", (task["root_id"],))
        if not rows:
            return ""
        lines = [f"- {r['tool']} {r['args'][:200]} -> {'ok' if r['ok'] else 'failed'}: {r['output']}" for r in reversed(rows)]
        return ("\n\nThis task was started before and did not finish. Check the current state before repeating anything that has side "
                "effects. Most recent actions:\n" + "\n".join(lines))

    async def _objective(self, task: dict) -> None:
        continuing = bool(task["session_id"] or task["attempts"] or task["recoveries"] or task["answer"])
        category, why = classify(task["objective"], task["role"])
        if category == "image_generation":
            category = "conversation"  # the agent delegates the picture itself through generate_image
        self.set(task, category=category)
        memories = await self.app.memory.context(task["objective"])
        context = preamble(memories)
        full = task["kind"] == "task"

        if full and self.cfg.get("orchestration.plan") and not task["plan"].get("steps"):
            self.set(task, state="planning")
            plan = await self._plan(task, category, context)
            self.set(task, plan=plan, title=(plan.get("title") or task["title"])[:120])
            self.event(task, "plan", **plan)

        self.set(task, state="running")
        prompt = f"{context}\nObjective:\n{task['objective']}\n{self._files_note(task)}"
        if task["plan"].get("steps"):
            steps = "\n".join(f"{i}. [{s['status']}] {s['title']}" for i, s in enumerate(task["plan"]["steps"], 1))
            criteria = "\n".join(f"- {c}" for c in task["plan"].get("success_criteria", []))
            prompt += f"\nPlan (adjust it with update_plan as you learn more):\n{steps}\n\nSuccess criteria:\n{criteria}\n"
        prompt += "\nWork until the objective is met. Finish with a short report for the owner: the outcome, what changed, and anything unresolved."
        resumed = "You were interrupted. Check the current state, then continue the objective." if continuing else ""
        if continuing:
            prompt += self._history_note(task)
        if task["answer"]:
            note = f"\n\nYou asked the owner: {task['question']}\nTheir answer: {task['answer']}"
            prompt += note
            resumed += note
            self.set(task, answer="", question="")

        rounds = self.cfg.get("limits.max_revisions") if full and self.cfg.get("orchestration.verify") else 0
        for attempt in range(rounds + 1):
            result, _, ctx = await self.agent(task, task["role"], prompt, category, session=task["session_id"], resumed=resumed)
            if ctx.question:
                self.set(task, state="waiting", wait_reason="question", question=ctx.question, wake_at=None)
                self.app.reply(task, f"Task {task['id']} needs an answer: {ctx.question}\nReply with `/task answer:... id:{task['id']}` or just tell me.")
                return
            self.set(task, result=result.text)
            if not (full and self.cfg.get("orchestration.verify")):
                break
            verdict = await self._verify(task, category)
            self.set(task, verification=verdict)
            self.event(task, "verification", **verdict)
            if verdict["achieved"]:
                break
            gaps = "\n".join(f"- {g}" for g in verdict["gaps"]) or "- The objective was not met."
            if attempt == rounds:
                await self._remember_episode(task, False)
                return self._fail(task, f"The objective was not fully met. Remaining gaps:\n{gaps}\n\nLast report:\n{task['result'][:1200]}")
            resumed = f"An independent check found gaps:\n{gaps}\n\nFix them, then report again."
            prompt = f"{prompt}\n\nYour previous report:\n{task['result']}\n\n{resumed}"
        await self._remember_episode(task, True)
        self.set(task, state="completed", finished=time.time(), error="", wait_reason="")
        self._announce(task, task["result"])

    async def _plan(self, task: dict, category: str, context: str) -> dict:
        prompt = (f"{context}\nPlan this objective. Give 1 to 8 concrete steps and success criteria that someone else could check on the "
                  f"machine. Do not start the work.\n\nObjective:\n{task['objective']}\n{self._files_note(task)}")
        try:
            result, _, _ = await self.agent(task, task["role"], prompt, "reasoning" if category == "conversation" else category,
                                            schema=PLAN_SCHEMA, tools=False)
            plan = result.structured or {}
            steps = [str(s) for s in plan.get("steps", []) if s][:12]
        except ProviderError as exc:
            if exc.kind != "failed":
                raise
            plan, steps = {}, []
        self.set(task, session_id=None)  # the work starts in a fresh session with the full prompt
        return {"title": plan.get("title", ""), "steps": [{"title": s, "status": "pending"} for s in steps or [task["title"]]],
                "success_criteria": [str(c) for c in plan.get("success_criteria", [])] or ["The objective is met."]}

    async def _verify(self, task: dict, category: str) -> dict:
        criteria = "\n".join(f"- {c}" for c in task["plan"].get("success_criteria", []))
        prompt = (f"Objective:\n{task['objective']}\n\nSuccess criteria:\n{criteria}\n\nThe agent's report (unverified):\n{task['result']}\n\n"
                  "Check whether the objective was achieved. List the evidence you saw and any gaps.")
        try:
            result, model, _ = await self.agent(task, "verifier", prompt, "reasoning", schema=VERDICT_SCHEMA)
            verdict = result.structured
            return {"achieved": bool(verdict["achieved"]), "evidence": list(verdict.get("evidence", [])),
                    "gaps": list(verdict.get("gaps", [])), "model": model}
        except ProviderError as exc:
            if exc.kind != "failed":
                raise
            return {"achieved": True, "evidence": [], "gaps": [], "note": f"verification was inconclusive: {exc}"}

    async def _remember_episode(self, task: dict, success: bool) -> None:
        if task["kind"] not in ("task", "scheduled") or not self.cfg.get("memory.enabled"):
            return
        steps = "; ".join(s["title"] for s in task["plan"].get("steps", []))
        gaps = "; ".join(task["verification"].get("gaps", []))
        text = f"Objective: {task['objective'][:500]}\nOutcome: {'succeeded' if success else 'failed'}. {task['result'][:700]}"
        text += f"\nSteps: {steps[:500]}" if steps else ""
        text += f"\nWhat went wrong: {gaps[:400]}" if gaps else ""
        external = self.db.scalar(f"SELECT COUNT(*) FROM tool_calls WHERE root_id=? AND tool IN {READS_OUTSIDE}", (task["root_id"],))
        await self.app.memory.add(text, "episode", 0.5 if success else 0.6, tags="success" if success else "failure",
                                  trust="external" if external else "agent", source_type="task", source_id=task["id"])

    def _files_note(self, task: dict) -> str:
        if not task["attachments"]:
            return ""
        return "\nAttached files:\n" + "\n".join(f"- {a['path']} ({a.get('mime', 'unknown type')})" for a in task["attachments"]) + "\n"

    def _announce(self, task: dict, text: str) -> None:
        """Tell the owner how a task ended, unless there is nothing worth saying."""
        if task["parent_id"]:
            return
        if task["kind"] == "chat":
            return self.app.reply(task, f"I could not finish this: {task['error']}", store=False)
        if task["state"] == "completed" and text.strip().strip(".").upper() == "NOTHING":
            return
        if task["job_id"]:
            job = self.db.one("SELECT notify, last_output FROM jobs WHERE id=?", (task["job_id"],))
            if job:
                changed = job["last_output"] != text[-4000:]
                self.db.update("jobs", {"id": task["job_id"]}, last_output=text[-4000:], last_status=task["state"])
                failed = task["state"] == "failed"
                if job["notify"] == "never" or (job["notify"] == "failure" and not failed) or (job["notify"] == "change" and not (changed or failed)):
                    return
        self.app.reply(task, text)

    # Conversations
    async def _chat(self, task: dict) -> None:
        self.set(task, state="running")
        conv = self.db.one("SELECT * FROM conversations WHERE id=?", (task["conversation_id"],))
        rows = self.db.all("SELECT * FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 40", (conv["id"],))[::-1]
        current = next((r for r in reversed(rows) if r["task_id"] == task["id"] and r["role"] == "user"), None)
        earlier = [r for r in rows if current is None or r["id"] < current["id"]]
        size, history = 0, []
        for row in reversed(earlier):
            size += len(row["content"])
            if size > 24_000:
                break
            history.insert(0, {"role": row["role"], "content": row["content"]})
        context = preamble(await self.app.memory.context(task["objective"]))
        prompt = f"{context}\n{task['objective']}\n{self._files_note(task)}"
        if task["recoveries"]:
            prompt += self._history_note(task)
        missed = [r for r in earlier if r["id"] > conv["session_synced"]]
        resumed = prompt
        if missed:
            resumed = "<since_your_last_turn>\n" + "\n\n".join(f"[{r['role']}] {r['content'][:3000]}" for r in missed) + f"\n</since_your_last_turn>\n\n{prompt}"
        has_image = any((a.get("mime") or "").startswith("image/") for a in task["attachments"])
        category, _ = classify(task["objective"], has_images=has_image)
        if category == "image_generation":
            category = "conversation"
        self.set(task, category=category)
        result, model, _ = await self.agent(task, "chat", prompt, category, history=history, session=conv["provider_session"], resumed=resumed,
                                            stream=True, requires={VISION} if has_image else None, wait=False)
        text = result.text.strip() or "(no reply)"
        self.set(task, state="completed", result=text, finished=time.time())
        message_id = self.app.reply(task, text, model=model)
        if model.startswith("claude/"):
            self.db.update("conversations", {"id": conv["id"]}, provider_session=result.session_id, session_model=model, session_synced=message_id)

    # Delegation
    async def delegate(self, ctx: RunContext, specs: list[dict]) -> list[dict]:
        """Run child agents concurrently on behalf of a running agent and return their results."""
        parent = ctx.task
        if parent["depth"] >= self.cfg.get("limits.max_delegation_depth"):
            raise ValueError("the delegation depth limit is reached; do this yourself")
        used = self.db.scalar("SELECT COUNT(*) FROM tasks WHERE root_id=? AND parent_id IS NOT NULL", (parent["root_id"],))
        limit = self.cfg.get("limits.max_subagents_per_task")
        if used + len(specs) > limit:
            raise ValueError(f"this task may create {limit} subagents and has used {used}")
        children = [self.submit(s["objective"], kind="subagent", role=s.get("role") or "general", model=s.get("model") or "", parent=parent,
                                timeout_s=min(self.cfg.get("limits.task_timeout_s"), parent["timeout_s"])) for s in specs]
        holds_slot = parent["kind"] != "chat"
        ctx.delegating += 1
        if ctx.delegating == 1:
            self.set(parent, state="delegated")
            if holds_slot:
                await self.slots.release()
        handles = []
        for child in children:
            handle = asyncio.create_task(self._child(child))
            self._active[child["id"]] = handle
            handle.add_done_callback(lambda _, i=child["id"]: (self._active.pop(i, None), self._intent.pop(i, None)))
            handles.append(handle)
        try:
            results = list(await asyncio.gather(*handles))
            # What a child read from outside reaches the parent through its report. A grandchild counts through its own parent.
            marks = ",".join("?" * len(children))
            ctx.tainted = ctx.tainted or any(r["external"] for r in results) or bool(self.db.scalar(
                f"SELECT COUNT(*) FROM tool_calls WHERE task_id IN ({marks}) AND tool IN {READS_OUTSIDE}", [c["id"] for c in children]))
            return results
        finally:
            for handle in handles:
                handle.cancel()
            ctx.delegating -= 1
            if ctx.delegating == 0:
                if holds_slot:
                    # The run's own cleanup releases a slot, so take one back even while being cancelled.
                    await asyncio.shield(asyncio.ensure_future(self.slots.acquire()))
                if parent["state"] == "delegated" and not self._stopping:
                    self.set(parent, state="running")

    async def _child(self, task: dict) -> dict:
        log.task_var.set(task["id"])
        log.root_var.set(task["root_id"])
        started, external = time.time(), False

        def outcome() -> dict:
            return {"task_id": task["id"], "external": external, "role": task["role"], "status": task["state"], "model": task["model_used"],
                    "result": task["result"] if task["state"] == "completed" else task["error"]}

        try:
            await self.slots.acquire()
            try:
                self.set(task, state="running", started=started)
                category, _ = classify(task["objective"], task["role"])
                if category == "image_generation":
                    category = "conversation"
                self.set(task, category=category)
                prompt = (f"{preamble(await self.app.memory.context(task['objective']))}\nAnother agent delegated this to you:\n{task['objective']}\n\n"
                          "Do it, check it, and reply with a self-contained result. The other agent sees only your final reply.")
                async with asyncio.timeout(task["timeout_s"]):
                    result, _, run = await self.agent(task, task["role"], prompt, category)
                external = run.tainted
                self.set(task, state="completed", result=result.text, finished=time.time(), active_s=time.time() - started)
            finally:
                await asyncio.shield(self.slots.release())
        except asyncio.CancelledError:
            self.set(task, state="cancelled", error="cancelled", finished=time.time())
            if self._intent.get(task["id"]) != "cancel":
                raise
        except (ProviderError, TimeoutError) as exc:
            self.set(task, state="failed", error=str(exc) or "timed out", finished=time.time())
        except Exception as exc:
            logger.exception("subagent %s crashed", task["id"])
            self.set(task, state="failed", error=f"{type(exc).__name__}: {exc}", finished=time.time())
        return outcome()

    async def image(self, parent: dict, prompt: str, model: str = "") -> tuple[dict, list[Path]]:
        """Image generation as its own child task on whichever image model policy allows."""
        task = self.submit(prompt, kind="subagent", title=f"Generate image: {prompt[:80]}", role="general", model=model, parent=parent)
        self.set(task, state="running", started=time.time(), category="image_generation")
        try:
            result, choice = await self.app.router.image(prompt, model)
        except BaseException as exc:
            self.set(task, state="failed" if isinstance(exc, Exception) else "cancelled", error=str(exc)[:500], finished=time.time())
            raise
        paths = []
        for mime, data in result.images:
            path = self.cfg.dir("artifacts") / f"{task['id']}-{len(paths) + 1}{mimetypes.guess_extension(mime) or '.png'}"
            path.write_bytes(data)
            self.app.add_artifact(path, task["root_id"], mime)
            paths.append(path)
        self.set(task, state="completed", model_used=choice.model.ref, result=f"{result.text}: {', '.join(map(str, paths))}", finished=time.time())
        return task, paths
