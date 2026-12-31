"""Filesystem skills: a folder with SKILL.md (YAML frontmatter plus instructions), scripts, and optional tools.

    ---
    name: disk-report
    description: When and why to use this skill
    tools:
      - name: usage
        description: Summarize disk usage
        script: scripts/usage.sh        # receives the arguments as JSON on stdin
        parameters: {type: object, properties: {path: {type: string}}}
    ---

Only names and descriptions go into prompts; the body loads when an agent uses the skill.
Every change stores a full copy under .versions, so any version can be restored.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import shutil
import tempfile
import time
from pathlib import Path

import jsonschema
import yaml

from . import log
from .tools.host import child_env
from .tools.registry import Tool, ToolResult

logger = log.get("skills")
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{1,48}$")
BUILTIN = Path(__file__).parent / "skills_builtin"


class SkillError(ValueError):
    pass


def parse(folder: Path) -> tuple[dict, str]:
    file = folder / "SKILL.md"
    if not file.is_file():
        raise SkillError("SKILL.md is missing")
    match = re.match(r"^---\n(.*?)\n---\n?(.*)$", file.read_text(), re.S)
    if not match:
        raise SkillError("SKILL.md needs YAML frontmatter between --- lines")
    try:
        meta = yaml.safe_load(match[1])
    except yaml.YAMLError as exc:
        raise SkillError(f"invalid frontmatter: {exc}") from exc
    if not isinstance(meta, dict):
        raise SkillError("frontmatter must be a mapping")
    return meta, match[2].strip()


async def _run(*cmd: str, cwd: Path, timeout: float = 120, stdin: bytes = b"") -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(*cmd, cwd=cwd, env=child_env(), stdin=asyncio.subprocess.PIPE,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(stdin), timeout)
    except BaseException as exc:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        if isinstance(exc, asyncio.TimeoutError):
            return 124, f"timed out after {timeout}s"
        raise
    return proc.returncode, out.decode(errors="replace")


async def validate(folder: Path, run_test: bool = True) -> dict:
    """Raise SkillError unless the skill is well formed, its scripts parse, and its self-test passes."""
    meta, body = parse(folder)
    name, description = meta.get("name", ""), meta.get("description", "")
    if not isinstance(name, str) or not NAME.match(name):
        raise SkillError("name must be 2-49 characters: lowercase letters, digits and hyphens")
    if not isinstance(description, str) or len(description) < 10:
        raise SkillError("description must say when to use the skill")
    if not body:
        raise SkillError("the instructions are empty")
    root = folder.resolve()
    for path in folder.rglob("*"):
        if path.is_symlink() and not path.resolve().is_relative_to(root):
            raise SkillError(f"{path.name} links outside the skill")
    for tool in meta.get("tools") or []:
        if not isinstance(tool, dict) or not re.match(r"^[a-z][a-z0-9_]{0,30}$", str(tool.get("name", ""))):
            raise SkillError("each tool needs a snake_case name")
        script = (folder / str(tool.get("script", ""))).resolve()
        if not script.is_file() or not script.is_relative_to(root):
            raise SkillError(f"tool {tool['name']}: script not found inside the skill")
        try:
            jsonschema.Draft202012Validator.check_schema(tool.get("parameters") or {"type": "object"})
        except jsonschema.SchemaError as exc:
            raise SkillError(f"tool {tool['name']}: invalid parameters schema") from exc
    checks = {".sh": ("bash", "-n"), ".py": ("python3", "-c", "import ast,sys; ast.parse(open(sys.argv[1], 'rb').read(), sys.argv[1])"), ".js": ("node", "--check")}
    for path in folder.rglob("*"):
        if path.suffix in checks and path.is_file() and shutil.which(checks[path.suffix][0]):
            code, out = await _run(*checks[path.suffix], str(path.resolve()), cwd=folder)
            if code:
                raise SkillError(f"{path.name} has a syntax error: {out[-500:]}")
    test = folder / "scripts" / "test.sh"
    if run_test and test.is_file():
        code, out = await _run("bash", str(test.resolve()), cwd=folder)
        if code:
            raise SkillError(f"scripts/test.sh failed ({code}): {out[-800:]}")
    return meta


class Skills:
    def __init__(self, cfg, db, registry, bus):
        self.cfg, self.db, self.registry, self.bus = cfg, db, registry, bus
        self.root = cfg.dir("skills")
        self._lock = asyncio.Lock()

    def folder(self, name: str) -> Path:
        if not NAME.match(name):
            raise SkillError("invalid skill name")
        return self.root / name

    def _version_dir(self, name: str, version: int) -> Path:
        return self.root / ".versions" / name / str(version)

    def get(self, name: str) -> dict:
        row = self.db.one("SELECT * FROM skills WHERE name=?", (name,))
        if not row:
            raise SkillError(f"no skill named {name}")
        return row

    def listing(self) -> list[dict]:
        rows = self.db.all("SELECT * FROM skills ORDER BY name")
        for row in rows:
            row["versions"] = self.db.all("SELECT version, note, created FROM skill_versions WHERE name=? ORDER BY version DESC", (row["name"],))
        return rows

    def catalog(self) -> str:
        rows = self.db.all("SELECT name, description FROM skills WHERE enabled=1 ORDER BY uses DESC, name")
        return "\n".join(f"- {r['name']}: {r['description']}" for r in rows)

    async def start(self) -> None:
        """Install new or changed built-in skills and register the tools of enabled skills."""
        for source in sorted(BUILTIN.iterdir()) if BUILTIN.exists() else []:
            if not (source / "SKILL.md").exists():
                continue
            row = self.db.one("SELECT * FROM skills WHERE name=?", (source.name,))
            digest = _digest(source)
            if row is None or (row["origin"] == "builtin" and row["source"] != digest):
                await self.install_folder(source, origin="builtin", source=digest, enabled=row is None or bool(row["enabled"]),
                                          note="bundled")
        self.refresh_tools()

    async def install_folder(self, folder: Path, origin: str, source: str = "", enabled: bool = True, note: str = "",
                             run_test: bool = True) -> dict:
        """Validate, store as a new version, then swap into place."""
        async with self._lock:
            meta = await validate(folder, run_test)
            name, now = meta["name"], time.time()
            row = self.db.one("SELECT * FROM skills WHERE name=?", (name,))
            version = (self.db.scalar("SELECT MAX(version) FROM skill_versions WHERE name=?", (name,)) or 0) + 1
            stored = self._version_dir(name, version)
            shutil.rmtree(stored, ignore_errors=True)
            shutil.copytree(folder, stored, ignore=shutil.ignore_patterns(".git", "__pycache__"))
            live, fresh, old = self.folder(name), self.root / f".new-{name}", self.root / f".old-{name}"
            shutil.rmtree(fresh, ignore_errors=True)
            shutil.rmtree(old, ignore_errors=True)
            shutil.copytree(stored, fresh)
            if live.exists():
                live.rename(old)
            fresh.rename(live)
            shutil.rmtree(old, ignore_errors=True)
            with self.db.tx():
                self.db.insert("skill_versions", name=name, version=version, note=note, created=now)
                if row:
                    self.db.update("skills", {"name": name}, description=meta["description"], version=version, origin=origin,
                                   source=source, enabled=int(enabled), updated=now)
                else:
                    self.db.insert("skills", name=name, description=meta["description"], version=version, enabled=int(enabled),
                                   origin=origin, source=source, created=now, updated=now)
            self.refresh_tools()
            log.event(logger, "skill installed", skill=name, version=version, origin=origin)
            self.bus.publish("skills.changed", name=name)
            return {"name": name, "version": version, "enabled": enabled}

    def refresh_tools(self) -> None:
        self.registry.remove_group("skill")
        for row in self.db.all("SELECT name FROM skills WHERE enabled=1"):
            try:
                meta, _ = parse(self.folder(row["name"]))
            except (SkillError, OSError) as exc:
                log.event(logger, "skill skipped", skill=row["name"], error=str(exc))
                continue
            for tool in meta.get("tools") or []:
                self.registry.add(self._make_tool(row["name"], tool))

    def _make_tool(self, skill: str, spec: dict) -> Tool:
        script = self.folder(skill) / spec["script"]
        runner = {".py": "python3", ".js": "node"}.get(script.suffix, "bash")

        async def run(ctx, **args):
            self.db.execute("UPDATE skills SET uses=uses+1, last_used=? WHERE name=?", (time.time(), skill))
            code, out = await _run(runner, str(script), cwd=script.parent, timeout=float(spec.get("timeout_s", 600)),
                                   stdin=json.dumps(args).encode())
            return ToolResult(out, ok=code == 0)

        return Tool(f"{skill.replace('-', '_')}__{spec['name']}", f"[skill {skill}] {spec.get('description', '')}",
                    spec.get("parameters") or {"type": "object", "properties": {}}, run, "skill")

    def load(self, name: str) -> str:
        row = self.get(name)
        if not row["enabled"]:
            raise SkillError(f"{name} is disabled")
        _, body = parse(self.folder(name))
        self.db.execute("UPDATE skills SET uses=uses+1, last_used=? WHERE name=?", (time.time(), name))
        files = [str(p.relative_to(self.folder(name))) for p in sorted(self.folder(name).rglob("*")) if p.is_file() and p.name != "SKILL.md"]
        extra = f"\n\nFiles in {self.folder(name)}:\n" + "\n".join(f"- {f}" for f in files) if files else ""
        return body + extra

    def set_enabled(self, name: str, enabled: bool) -> None:
        self.get(name)
        self.db.update("skills", {"name": name}, enabled=int(enabled), updated=time.time())
        self.refresh_tools()

    def remove(self, name: str) -> None:
        self.get(name)
        shutil.rmtree(self.folder(name), ignore_errors=True)
        shutil.rmtree(self.root / ".versions" / name, ignore_errors=True)
        with self.db.tx():
            self.db.execute("DELETE FROM skills WHERE name=?", (name,))
            self.db.execute("DELETE FROM skill_versions WHERE name=?", (name,))
        self.refresh_tools()

    async def save(self, name: str, description: str, instructions: str, files: dict[str, str] | None = None,
                   tools: list[dict] | None = None, note: str = "", hold: bool = False) -> dict:
        """Create or update a skill written by an agent. With `hold` it is only checked and put aside: nothing of it runs, not even its test."""
        if not NAME.match(name):
            raise SkillError("name must be 2-49 characters: lowercase letters, digits and hyphens")
        meta = {"name": name, "description": description}
        if tools:
            meta["tools"] = tools
        with tempfile.TemporaryDirectory(dir=self.cfg.dir("run")) as tmp:
            folder = Path(tmp) / name
            folder.mkdir()
            current = self.folder(name)
            if current.exists():  # start from the current files so an update may send only what changed
                shutil.copytree(current, folder, dirs_exist_ok=True)
                old, _ = parse(current)
                if tools is None and old.get("tools"):
                    meta["tools"] = old["tools"]
            (folder / "SKILL.md").write_text(f"---\n{yaml.safe_dump(meta, sort_keys=False)}---\n\n{instructions.strip()}\n")
            for rel, content in (files or {}).items():
                target = (folder / rel).resolve()
                if not target.is_relative_to(folder.resolve()) or rel == "SKILL.md":
                    raise SkillError(f"invalid file path {rel}")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
            row = self.db.one("SELECT origin, source, enabled, version FROM skills WHERE name=?", (name,))
            if hold:
                await validate(folder, run_test=False)
                ident = secrets.token_hex(8)
                shutil.copytree(folder, self.held(ident), ignore=shutil.ignore_patterns(".git", "__pycache__"))
                return {"pending": ident, "base": row["version"] if row else 0}
            return await self.install_folder(folder, origin="agent", source=(row or {}).get("source", ""),
                                             enabled=bool(row["enabled"]) if row else True, note=note)

    # Versions that wait for the owner
    def held(self, ident: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{16}", ident):
            raise SkillError("invalid id")
        return self.root / ".pending" / ident

    def show(self, ident: str) -> str:
        """Every file of a held version as text; SKILL.md first."""
        folder = self.held(ident)
        files = sorted((p for p in folder.rglob("*") if p.is_file()), key=lambda p: (p.name != "SKILL.md", str(p)))
        return "\n\n".join(f"{p.relative_to(folder)}:\n{p.read_text(errors='replace').strip()}" for p in files)

    async def release(self, ident: str, name: str, base: int, note: str) -> dict:
        folder = self.held(ident)
        if not folder.is_dir():
            raise SkillError("this version is no longer there")
        row = self.db.one("SELECT source, enabled, version FROM skills WHERE name=?", (name,))
        if (row["version"] if row else 0) != base:
            raise SkillError(f"{name} was changed in the meantime, so this version would undo that")
        done = await self.install_folder(folder, origin="agent", source=row["source"] if row else "", enabled=bool(row["enabled"]) if row else True, note=note)
        shutil.rmtree(folder, ignore_errors=True)
        return done

    def forget_held(self, keep: set[str]) -> int:
        gone = [p for p in (self.root / ".pending").glob("*") if p.name not in keep]
        for path in gone:
            shutil.rmtree(path, ignore_errors=True)
        return len(gone)

    async def install(self, source: str) -> list[dict]:
        """Install from a local folder or a git URL. Third-party skills start disabled: their scripts run with full access."""
        local = Path(source).expanduser()
        with tempfile.TemporaryDirectory(dir=self.cfg.dir("run")) as tmp:
            if local.is_dir():
                base = local
            elif re.match(r"^(https://|git@|ssh://)[\w.@:/~+-]+$", source):
                code, out = await _run("git", "clone", "--depth", "1", "--", source, "repo", cwd=Path(tmp), timeout=180)
                if code:
                    raise SkillError(f"git clone failed: {out[-400:]}")
                base = Path(tmp) / "repo"
            else:
                raise SkillError("give a local folder or an https/ssh git URL")
            folders = [base] if (base / "SKILL.md").exists() else sorted(p.parent for p in base.glob("**/SKILL.md"))[:50]
            if not folders:
                raise SkillError("no SKILL.md found")
            done = []
            for folder in folders:
                name = str(parse(folder)[0].get("name", ""))
                row = self.db.one("SELECT enabled, source FROM skills WHERE name=?", (name,))
                if row and row["source"] != source:
                    raise SkillError(f"a different skill named {name} is already installed")
                done.append(await self.install_folder(folder, origin="installed", source=source,
                                                      enabled=bool(row and row["enabled"]), note=f"from {source}", run_test=False))
            return done

    async def update(self, name: str) -> list[dict]:
        row = self.get(name)
        if row["origin"] != "installed":
            raise SkillError("only skills installed from a source can be updated")
        return await self.install(row["source"])

    async def rollback(self, name: str, version: int) -> dict:
        row = self.get(name)
        folder = self._version_dir(name, version)
        if not folder.exists():
            raise SkillError(f"{name} has no stored version {version}")
        return await self.install_folder(folder, origin=row["origin"], source=row["source"], enabled=bool(row["enabled"]),
                                         note=f"rollback to v{version}", run_test=False)


def _digest(folder: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        digest.update(str(path.relative_to(folder)).encode() + path.read_bytes())
    return digest.hexdigest()[:16]
