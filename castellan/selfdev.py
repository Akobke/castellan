"""Controlled self-modification: worktree -> tests -> owner approval -> fast-forward -> guarded restart.

`scripts/bootguard.py` runs before every start. If an update does not reach a healthy
state within three starts, it restores the previous commit (and database, if the
update migrated it).
"""
from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

from . import container, log, verify
from .db import new_id
from .tools.host import child_env

logger = log.get("selfdev")
SOURCE = Path(__file__).resolve().parent.parent


class SelfDev:
    def __init__(self, app):
        self.app, self.cfg, self.db = app, app.cfg, app.db
        self.source = SOURCE
        self.state_file = self.cfg.home / "run" / "update.json"

    def _changeable(self) -> None:
        if container.inside():
            raise ValueError(container.UPDATE)

    async def _cmd(self, *cmd: str, cwd: Path | None = None, timeout: float = 900, env: dict | None = None) -> tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=cwd or self.source, env={**child_env(), **(env or {})}, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return 124, "timed out"
        return proc.returncode, out.decode(errors="replace")

    async def _git(self, *args: str, cwd: Path | None = None) -> str:
        code, out = await self._cmd("git", *args, cwd=cwd)
        if code:
            raise RuntimeError(f"git {args[0]} failed: {out[-500:]}")
        return out.strip()

    def _tree(self, ident: str) -> Path:
        path = self.cfg.dir("dev") / ident
        if not ident.isalnum() or not path.is_dir():
            raise ValueError(f"no worktree {ident}")
        return path

    async def start(self) -> str:
        self._changeable()
        if not self.cfg.get("self_update.enabled"):
            raise ValueError("self-update is disabled in settings")
        if not (self.source / ".git").exists():
            raise ValueError("this installation is not a Git checkout")
        ident = new_id()
        path = self.cfg.dir("dev") / ident
        await self._git("worktree", "add", "-b", f"self/{ident}", str(path), "HEAD")
        return f"Worktree {ident} is at {path}. Edit there, add tests, then call test and propose with id={ident}."

    async def test(self, ident: str) -> tuple[bool, str]:
        self._changeable()
        path = self._tree(ident)
        code, out = await self._cmd(sys.executable, "-m", "pytest", "-q", "-x", cwd=path, env={"PYTHONPATH": str(path)})
        return code == 0, out[-6000:]

    async def propose(self, ident: str, summary: str) -> str:
        self._changeable()
        if not summary.strip():
            raise ValueError("a summary is required")
        path = self._tree(ident)
        ok, out = await self.test(ident)
        if not ok:
            return f"Not proposed: tests fail.\n{out}"
        await self._git("add", "-A", cwd=path)
        if await self._git("status", "--porcelain", cwd=path):
            await self._git("-c", "user.name=Castellan", "-c", "user.email=castellan@localhost", "commit", "-m", summary, cwd=path)
        head = await self._git("rev-parse", "HEAD", cwd=path)
        stat = await self._git("diff", "--stat", f"{await self._git('rev-parse', 'HEAD')}..{head}")
        if not stat:
            return "Nothing changed, so there is nothing to propose."
        self.db.set_setting("self_update.proposal", {"id": ident, "commit": head, "summary": summary, "stat": stat, "created": time.time()})
        if not self.app.approvals.needed("self_update"):
            return await self.apply("policy")
        self.app.approvals.request("self_update", "Install a self-update", f"{summary}\n```\n{stat[-1200:]}\n```\nTests pass. It restarts me and rolls back by itself if it does not start.",
                                   {"commit": head}, "agent")
        return "Proposed. The owner has to approve it before it is installed."

    def prepare(self, previous: str, commit: str) -> None:
        """Save what a rollback needs and arm the guard that runs before every start."""
        self._changeable()
        self.cfg.dir("run")
        copy = self.cfg.home / "run" / "pre-update.db"
        source, dest = sqlite3.connect(self.cfg.db_path), sqlite3.connect(copy)
        with dest:
            source.backup(dest)
        state = dest.execute("PRAGMA integrity_check").fetchone()[0]
        source.close()
        dest.close()
        copy.chmod(0o600)
        if state != "ok":
            raise RuntimeError(f"the database is damaged, so nothing is updated: {state}")
        settings_copy = self.cfg.home / "run" / "pre-update-config"
        shutil.rmtree(settings_copy, ignore_errors=True)
        shutil.copytree(self.cfg.config_dir, settings_copy)
        # The guard must come from the version that works now, not from the update it guards.
        shutil.copy(self.source / "scripts" / "bootguard.py", self.cfg.home / "run" / "bootguard.py")
        self.state_file.write_text(json.dumps({"state": "pending", "attempts": 0, "source": str(self.source), "previous": previous,
                                               "commit": commit, "db": str(self.cfg.db_path), "db_copy": str(copy),
                                               "config": str(self.cfg.config_dir), "config_copy": str(settings_copy), "counts": verify.counts(copy)}))

    async def apply(self, actor: str) -> str:
        """Install the proposal. The caller restarts the service."""
        self._changeable()
        proposal = self.db.setting("self_update.proposal")
        if not proposal:
            raise ValueError("there is no proposal to apply")
        if await self._git("status", "--porcelain", "--untracked-files=no"):
            raise ValueError("the installation has uncommitted changes; commit or discard them first")
        previous = await self._git("rev-parse", "HEAD")
        code, _ = await self._cmd("git", "merge-base", "--is-ancestor", previous, proposal["commit"])
        if code:
            raise ValueError("the installation changed since this was proposed; start again from the current version")
        changed = await self._git("diff", "--name-only", f"{previous}..{proposal['commit']}")
        self.prepare(previous, proposal["commit"])
        await self._git("merge", "--ff-only", proposal["commit"])
        if "pyproject.toml" in changed.splitlines():
            code, out = await self._cmd(sys.executable, "-m", "pip", "install", "-q", "-e", str(self.source))
            if code:
                await self._git("reset", "--hard", previous)
                self.state_file.unlink()
                raise RuntimeError(f"installing dependencies failed, update undone: {out[-400:]}")
        self.db.audit(actor, "self_update.apply", f"{previous[:10]} -> {proposal['commit'][:10]} {proposal['summary'][:300]}")
        self.db.set_setting("self_update.proposal", None)
        self.db.set_setting("self_update.previous", previous)
        await self._cmd("git", "worktree", "remove", "--force", str(self.cfg.home / "dev" / proposal["id"]))
        return f"Installed {proposal['commit'][:10]}. A restart activates it; it rolls back by itself if it does not start."

    async def rollback(self, actor: str) -> str:
        self._changeable()
        previous = self.db.setting("self_update.previous")
        if not previous:
            raise ValueError("there is no earlier version recorded")
        if await self._git("status", "--porcelain", "--untracked-files=no"):
            raise ValueError("the installation has uncommitted changes; commit or discard them first")
        current = await self._git("rev-parse", "HEAD")
        await self._git("branch", "-f", "self/rolled-back", current)  # keep the abandoned version reachable
        await self._git("reset", "--hard", previous)
        self.db.set_setting("self_update.previous", None)
        self.db.audit(actor, "self_update.rollback", f"{current[:10]} -> {previous[:10]}")
        return f"Back on {previous[:10]}. Restart to activate it."

    def mark_healthy(self) -> None:
        """Called once the service has run for a minute."""
        if container.inside() or not self.state_file.exists():
            return
        state = json.loads(self.state_file.read_text())
        if state["state"] == "pending":
            self.state_file.write_text(json.dumps({**state, "state": "good"}))
            self.app.notify(f"Update {state['commit'][:10]} is running.", title="Self-update", event="self_update")
        elif state["state"] == "rolled_back":
            self.state_file.write_text(json.dumps({**state, "state": "reported"}))
            self.app.notify("\n".join([f"Update {state['commit'][:10]} {state.get('reason', 'did not start')} and was rolled back.", *state.get("report", [])]),
                            title="Self-update", event="self_update")

    def status(self) -> dict:
        if container.inside():  # moved data may still tell of updates on the earlier machine
            return {"proposal": None, "previous": None, "last": None, "note": container.UPDATE}
        return {"proposal": self.db.setting("self_update.proposal"), "previous": self.db.setting("self_update.previous"),
                "last": json.loads(self.state_file.read_text()) if self.state_file.exists() else None}
