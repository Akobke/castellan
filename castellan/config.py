"""Configuration files: load, validate, reload while running, keep versions, and say where each value came from.

    <config>/   what the owner edits (YAML settings, Markdown prompts, one file per subagent)
    <data>/     database, conversations, memory, artifacts, earlier configuration versions
    <logs>/     logs
    <data>/secrets/castellan.env   credentials, mode 0600, never part of the configuration

A change is applied only if every file is valid. Otherwise the running configuration stays as it is, and a start
with a broken file uses that file's last valid version.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

from .schema import AGENT_KEYS, FILES, PROMPT_FILES, RETIRED, SECRET_NAME, SETTINGS, agent_problems, problem_with, prompt_problems

DEFAULT_FILES = Path(__file__).parent / "defaults"
SECRET_KEYS = ("DISCORD_TOKEN", "TELEGRAM_TOKEN", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "DASHBOARD_PASSWORD_HASH")


def _offer_mcp(folder: Path) -> None:
    """2: agents may use the tools of outside MCP servers. ensure_files does this too, except after an update that was undone and is repeated:
    then the old files are back, and their record no longer shows that nobody changed them."""
    for shipped in (DEFAULT_FILES / "agents").glob("*.yaml"):
        file, text = folder / "agents" / shipped.name, shipped.read_text()
        if ", mcp]" in text and file.is_file() and file.read_text() == text.replace(", mcp]", "]"):
            _write(file, text)


# Raise the version whenever an older release would refuse a file written by this one: a new setting, tool group or allowed value counts.
# Undoing an update brings the old configuration back only if this number changed (scripts/bootguard.py).
CONFIG_VERSION = 3
# Changes to the file layout between releases: version -> function(folder). Each runs once, after a backup.
CONFIG_MIGRATIONS: dict[int, Any] = {2: _offer_mcp, 3: lambda folder: None}  # 3: settings under learning. and servers.
_SECRET_LIKE = re.compile(r"sk-(ant|or|proj)-[\w-]{8,}|[MN][A-Za-z\d]{23,}\.[\w-]{6}\.[\w-]{27,}|\b\d{6,12}:[A-Za-z0-9_-]{30,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bAKIA[0-9A-Z]{16}\b")


class ConfigError(ValueError):
    def __init__(self, problems: list[dict]):
        super().__init__("; ".join(f"{p['file']}: {p['message']}" for p in problems))
        self.problems = problems


def merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in over.items():
        out[key] = merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else copy.deepcopy(value)
    return out


def locations(home: Path | None = None) -> tuple[Path, Path, Path]:
    """(config, data, logs). CASTELLAN_HOME puts everything in one folder; otherwise the XDG folders are used on Linux and macOS."""
    env = os.environ
    single = home or (Path(env["CASTELLAN_HOME"]).expanduser() if env.get("CASTELLAN_HOME") else None)
    if single:
        base = (single / "config", single / "data", single / "logs")
    else:
        def xdg(name: str, default: str) -> Path:
            return Path(env.get(name) or Path.home() / default).expanduser() / "castellan"

        base = (xdg("XDG_CONFIG_HOME", ".config"), xdg("XDG_DATA_HOME", ".local/share"), xdg("XDG_STATE_HOME", ".local/state") / "logs")
    names = ("CASTELLAN_CONFIG_DIR", "CASTELLAN_DATA_DIR", "CASTELLAN_LOG_DIR")
    return tuple(Path(env[n]).expanduser() if env.get(n) and not home else p for n, p in zip(names, base))


class Secrets:
    """An env file with mode 0600. The process environment wins, so systemd credentials work too.

    Besides the fixed names there are secrets for outside MCP servers, called MCP_<NAME>."""

    def __init__(self, path: Path):
        self.path = path
        self.reload()

    def reload(self) -> None:
        """Read the file again; `castellan set-secret` may have changed it."""
        self._stamp, self._values = self._mtime(), {}
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    self._values[key.strip()] = value.strip().strip("'\"")

    def _mtime(self) -> int:
        return self.path.stat().st_mtime_ns if self.path.exists() else 0

    def changed(self) -> bool:
        return self._mtime() != self._stamp

    def names(self) -> list[str]:
        """The fixed names and every stored secret of an MCP server."""
        found = {k.removeprefix("CASTELLAN_") for k in (*self._values, *os.environ) if k.startswith("CASTELLAN_MCP_")}
        return [*SECRET_KEYS, *sorted(n for n in found if SECRET_NAME.fullmatch(n) and self.get(n))]

    def get(self, key: str) -> str:
        return os.environ.get(f"CASTELLAN_{key}") or self._values.get(f"CASTELLAN_{key}", "")

    def set(self, key: str, value: str) -> None:
        if key not in SECRET_KEYS and not SECRET_NAME.fullmatch(key):
            raise ValueError(f"unknown secret {key}; use {', '.join(k for k in SECRET_KEYS if k != 'DASHBOARD_PASSWORD_HASH')}, or MCP_<NAME> for an MCP server")
        if key.startswith("MCP_") and 0 < len(value) < 8:
            raise ValueError("this is too short to be a credential, and too short to be recognized and kept out of logs")
        if any(c in value for c in "\r\n"):
            raise ValueError("secrets cannot contain newlines")
        full = f"CASTELLAN_{key}"
        self._values[full] = value
        lines = self.path.read_text().splitlines() if self.path.exists() else []
        lines = [ln for ln in lines if not ln.strip().startswith(f"{full}=")]
        if value:
            lines.append(f"{full}={value}")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        _write(self.path, "\n".join(lines) + "\n")

    def values(self) -> list[str]:
        return [v for v in (self.get(k) for k in self.names()) if v]


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")  # mkstemp creates 0600
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    os.replace(tmp, path)


class _Loader(yaml.SafeLoader):
    """Refuses duplicate keys, which YAML would otherwise resolve silently."""

    def construct_mapping(self, node, deep=False):
        keys = [self.construct_object(k, deep=True) for k, _ in node.value]
        double = next((k for i, k in enumerate(keys) if k in keys[:i]), None)
        if double is not None:
            raise yaml.constructor.ConstructorError(None, None, f"'{double}' appears twice", node.start_mark)
        return super().construct_mapping(node, deep)


def read_yaml(text: str) -> Any:
    try:
        return yaml.load(text, _Loader)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"line {mark.line + 1}: " if mark else ""
        raise ValueError(f"{where}{getattr(exc, 'problem', None) or exc}") from None


# Text templates and in-place edits that keep the owner's comments
def _dump(key: str, value: Any, prefix: str = "  ") -> list[str]:
    if not isinstance(value, (dict, list)):
        text = f"{key}: " + yaml.safe_dump(value, width=1000, allow_unicode=True).removesuffix("...\n")
    elif isinstance(value, list) and not any(isinstance(v, dict) for v in value):
        text = yaml.safe_dump({key: value}, default_flow_style=None, width=1000, allow_unicode=True, sort_keys=False)
    else:
        text = yaml.safe_dump({key: value}, default_flow_style=None, width=140, allow_unicode=True, sort_keys=False)
    return [prefix + line for line in text.rstrip("\n").splitlines()]


def template(file: str) -> str:
    """A settings file in which every setting is explained and shows its default, commented out."""
    out = ["# Remove the # in front of a setting to change it. Changes apply within seconds; an invalid file is ignored", "# and reported. Never put credentials here.", ""]
    section = ""
    for s in (s for s in SETTINGS.values() if s.file == file):
        group, key = s.path.split(".")
        if group != section:
            out += ([""] if section else []) + [f"{group}:"]
            section = group
        notes = s.help + (f" One of: {', '.join(c or '(empty)' for c in s.choices)}." if s.choices else "") + (" Needs a restart." if s.restart else "")
        out += [f"  ## {notes}"] + _dump(key, s.default, "  # ")
    return "\n".join(out) + "\n"


def set_value(text: str, path: str, value: Any, comment_out: bool = False) -> str:
    """Change one `section.key` in a settings file and leave everything else as it is."""
    group, key = path.split(".")
    lines = text.splitlines()
    new = _dump(key, value, "  # " if comment_out else "  ")
    start = next((i for i, ln in enumerate(lines) if re.match(rf"{group}:\s*(#.*)?$", ln)), None)
    if start is None:
        if any(re.match(rf"{group}:", ln) for ln in lines):  # flow style: rewrite that section in block style
            data = read_yaml(text)
            data.setdefault(group, {})
            data[group] = {**(data[group] or {}), key: value}
            return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        return "\n".join([*lines, "", f"{group}:", *new]) + "\n"
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"[^\s#]", lines[i])), len(lines))
    for pattern, more in ((rf"\s+{re.escape(key)}\s*:", r"(\s*$|\s{3,}\S|\s+- )"), (rf"  # {re.escape(key)}:", r"  # (\s+\S|- )")):
        at = next((i for i in range(start + 1, end) if re.match(pattern, lines[i])), None)
        if at is not None:
            stop = at + 1
            while stop < end and lines[stop].strip() and re.match(more, lines[stop]):
                stop += 1
            return "\n".join(lines[:at] + new + lines[stop:]) + "\n"
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return "\n".join(lines[:end] + new + lines[end:]) + "\n"


class Config:
    def __init__(self, home: Path | None = None, overrides: dict | None = None):
        self.config_dir, self.home, self.log_dir = locations(Path(home) if home else None)
        self.secrets = Secrets(self.home / "secrets" / "castellan.env")
        self._overrides = overrides or {}  # used by tests only
        self.problems: list[dict] = []
        self._stamp: tuple = ()
        self._sources: dict[str, str] = {}
        self.data: dict = {}
        self.agents: dict[str, dict] = {}
        self.prompts: dict[str, str] = {}
        self.loaded_at = time.time()
        self._load(startup=True)
        self._boot = {p: self.get(p) for p, s in SETTINGS.items() if s.restart}

    # Files
    def path(self, file: str) -> Path:
        """The path of a configuration file, or an error if the name leads outside or is not one we read."""
        known = file in FILES or file in PROMPT_FILES or re.fullmatch(r"agents/[a-z][a-z0-9-]{1,30}\.yaml", file)
        if not known:
            raise ValueError(f"{file} is not a configuration file")
        return self.config_dir / file

    def file_names(self) -> list[str]:
        extra = {f"agents/{p.name}" for folder in (self.config_dir, DEFAULT_FILES) for p in (folder / "agents").glob("*.yaml")}
        return sorted({*FILES, *PROMPT_FILES, *extra})

    def default_text(self, file: str) -> str:
        shipped = DEFAULT_FILES / file
        return shipped.read_text() if shipped.exists() else template(file) if file in FILES else ""

    def read(self, file: str) -> str:
        path = self.path(file)
        return path.read_text() if path.exists() else self.default_text(file)

    def ensure_files(self) -> None:
        """Create missing files. Refresh files from an older release only if the owner never touched them."""
        record = self.home / "config-defaults.json"
        shipped = json.loads(record.read_text()) if record.exists() else {}
        for file in self.file_names():
            path, text = self.config_dir / file, self.default_text(file)
            if not text:
                continue
            digest = hashlib.sha256(text.encode()).hexdigest()
            untouched = path.exists() and shipped.get(file) == hashlib.sha256(path.read_bytes()).hexdigest()
            if not path.exists() or (untouched and shipped[file] != digest):
                _write(path, text)
                shipped[file] = digest
        _write(record, json.dumps(shipped, indent=1, sort_keys=True))
        version = self.config_dir / "VERSION"
        if not version.exists():
            version.write_text(f"{CONFIG_VERSION}\n")

    def migrate_files(self, target: int = CONFIG_VERSION, steps: dict | None = None) -> int:
        """Bring the folder to the current layout. The old one is copied to the backups first."""
        marker = self.config_dir / "VERSION"
        current = int(marker.read_text().strip() or 1) if marker.exists() else target
        if current > target:
            raise RuntimeError(f"the configuration was written by a newer release (layout {current}, this release knows {target})")
        if current < target:
            shutil.copytree(self.config_dir, self.dir("backups") / f"config-layout-{current}-{int(time.time())}")
            for number in range(current + 1, target + 1):
                (steps if steps is not None else CONFIG_MIGRATIONS)[number](self.config_dir)
                marker.write_text(f"{number}\n")
        return target

    # Loading
    def _parse(self, file: str, text: str, out: dict) -> list[str]:
        """Add a file's content to `out` and return its problems."""
        if _SECRET_LIKE.search(text):
            return ["this looks like it contains a credential; store it with `castellan set-secret` instead"]
        if file in PROMPT_FILES:
            out["prompts"][file] = text
            return prompt_problems(file, text)
        try:
            data = read_yaml(text) or {}
        except ValueError as exc:
            return [str(exc)]
        if file.startswith("agents/"):
            name = file[7:-5]
            problems = agent_problems(name, data)
            if not problems:
                out["agents"][name] = {**{k: copy.deepcopy(d) for k, (d, _) in AGENT_KEYS.items()}, **data}
            return problems
        if not isinstance(data, dict):
            return ["the file must contain sections"]
        problems = []
        for group, values in data.items():
            if values is None:
                continue
            if not isinstance(values, dict):
                problems.append(f"{group} must contain settings")
                continue
            for key, value in values.items():
                path = f"{group}.{key}"
                setting = SETTINGS.get(path)
                if path in RETIRED:
                    continue
                if not setting or setting.file != file:
                    problems.append(f"unknown setting {path}" + (f"; it belongs in {setting.file}" if setting else ""))
                elif problem := problem_with(setting, value):
                    problems.append(f"{path} {problem}")
                else:
                    if path in ("routing.policies", "workspace.naming", "notifications.routes", "memory.weights"):
                        value = {**setting.default, **value}  # entries you leave out keep their default
                    out["values"][path] = value
                    out["sources"][path] = file
        return problems

    def _build(self, texts: dict[str, str]) -> tuple[dict, list[dict]]:
        out: dict = {"values": {}, "sources": {}, "agents": {}, "prompts": {}}
        problems = [{"file": f, "message": m} for f, text in texts.items() for m in self._parse(f, text, out)]
        for name in ("chat", "verifier", "general"):
            if name not in out["agents"] and not any(p["file"] == f"agents/{name}.yaml" for p in problems):
                problems.append({"file": f"agents/{name}.yaml", "message": "this agent is required"})
            elif name in out["agents"] and not out["agents"][name]["enabled"]:
                problems.append({"file": f"agents/{name}.yaml", "message": "this agent is required and cannot be turned off"})
        return out, problems

    def _load(self, startup: bool = False) -> None:
        texts = {f: self.read(f) for f in self.file_names()}
        self._stamp = self._mtimes()
        built, problems = self._build(texts)
        self.problems = problems
        if problems:
            if not startup:
                raise ConfigError(problems)
            for file in {p["file"] for p in problems}:  # start with the last version that worked
                texts[file] = self.last_good(file) or self.default_text(file)
            texts = {f: t for f, t in texts.items() if t}
            built, left = self._build(texts)
            if left:
                raise ConfigError(left)
        self._apply(built)

    def _apply(self, built: dict) -> None:
        data: dict = {}
        for path, setting in SETTINGS.items():
            group, key = path.split(".")
            data.setdefault(group, {})[key] = copy.deepcopy(built["values"].get(path, setting.default))
        self.data = merge(data, self._overrides)
        self._sources, self.agents, self.prompts, self.loaded_at = built["sources"], built["agents"], built["prompts"], time.time()

    def _mtimes(self) -> tuple:
        paths = [self.config_dir / f for f in self.file_names()]
        return tuple((str(p), p.stat().st_mtime_ns if p.exists() else 0) for p in paths)

    def changed(self) -> bool:
        return self._mtimes() != self._stamp

    def reload(self, actor: str = "file") -> list[str]:
        """Apply the files if all of them are valid, else raise and keep the running configuration. Returns what changed."""
        before = (copy.deepcopy(self.data), copy.deepcopy(self.agents), dict(self.prompts))
        self._load()
        self.remember(actor)
        changes = [p for p in SETTINGS if _at(before[0], p) != self.get(p)]
        changes += [f"agents/{n}.yaml" for n in {*before[1], *self.agents} if before[1].get(n) != self.agents.get(n)]
        return changes + [f for f in self.prompts if before[2].get(f) != self.prompts[f]]

    def check(self, file: str, text: str) -> list[dict]:
        """Problems the configuration would have with this file content."""
        self.path(file)
        texts = {f: self.read(f) for f in self.file_names()}
        texts[file] = text
        return self._build(texts)[1]

    # Changes
    def save(self, file: str, text: str, actor: str = "owner") -> list[str]:
        """Validate, write and apply one file."""
        return self.save_all({file: text}, actor)

    def save_all(self, texts: dict[str, str], actor: str) -> list[str]:
        """Validate the whole set first; then write and apply it."""
        current = {f: self.read(f) for f in self.file_names()}
        if problems := self._build({**current, **texts})[1]:
            raise ConfigError(problems)
        self.remember("before " + actor)
        for file, text in texts.items():
            _write(self.path(file), text if text.endswith("\n") else text + "\n")
        return self.reload(actor)

    def delete_agent(self, name: str, actor: str = "owner") -> None:
        path = self.path(f"agents/{name}.yaml")
        if (DEFAULT_FILES / "agents" / path.name).exists():
            raise ValueError(f"{name} is bundled; set enabled: false in its file instead")
        self.remember("before " + actor)
        path.unlink()
        self.reload(actor)

    def configure(self, changes: dict[str, Any], actor: str = "owner") -> list[str]:
        """Set several `section.key` values at once, all or nothing. None restores the default."""
        texts: dict[str, str] = {}
        for path, value in changes.items():
            base = ".".join(path.split(".")[:2])
            setting = SETTINGS.get(base)
            if not setting or (path != base and not setting.free):
                raise ValueError(f"unknown setting: {path}")
            if path != base:  # one entry of a map
                current = dict(self.get(base) if self._sources.get(base) or base in self._pending(texts) else {})
                entry = path[len(base) + 1:]
                current.pop(entry, None) if value is None else current.__setitem__(entry, value)
                value = current
            if value is not None and (problem := problem_with(setting, value)):
                raise ValueError(f"{path} {problem}")
            text = texts.get(setting.file, self.read(setting.file))
            texts[setting.file] = set_value(text, base, setting.default if value is None else value, comment_out=value is None)
        return self.save_all(texts, actor)

    @staticmethod
    def _pending(texts: dict[str, str]) -> set[str]:
        return {f"{g}.{k}" for text in texts.values() for g, v in (read_yaml(text) or {}).items() for k in (v or {})}

    # Versions
    def _history(self, file: str) -> Path:
        return self.home / "config-history" / file.replace("/", "__")

    def versions(self, file: str) -> list[dict]:
        self.path(file)
        out = []
        for path in sorted(self._history(file).glob("*"), reverse=True) if self._history(file).exists() else []:
            stamp, _, actor = path.name.partition("~")
            out.append({"id": path.name, "created": int(stamp) / 1000, "actor": actor, "size": path.stat().st_size})
        return out

    def version_text(self, file: str, ident: str) -> str:
        path = self._history(file) / ident
        if not re.fullmatch(r"\d+~[\w. :-]*", ident) or not path.is_file():
            raise ValueError("no such version")
        return path.read_text()

    def last_good(self, file: str) -> str:
        known = self.versions(file)
        return self.version_text(file, known[0]["id"]) if known else ""

    def remember(self, actor: str) -> None:
        """Store files that differ from their newest stored version. Only called while they are valid."""
        if self.problems:
            return
        for file in self.file_names():
            text = self.read(file)
            if text and self.last_good(file) != text and (self.config_dir / file).exists():
                folder = self._history(file)
                stamp = int(time.time() * 1000)
                who = re.sub(r"[^\w. :-]", "_", actor)[:40]
                _write(folder / f"{stamp}~{who}", text)
                for old in sorted(folder.glob("*"))[:-self.get("retention.config_versions")]:
                    old.unlink()

    # Reading values
    def get(self, path: str, default: Any = None) -> Any:
        return _at(self.data, path, default)

    def describe(self) -> list[dict]:
        """Every setting with its value, origin and state, for the dashboard and `castellan config status`."""
        times = {f: (self.config_dir / f).stat().st_mtime if (self.config_dir / f).exists() else None for f in FILES}
        return [{"path": p, "value": self.get(p), "default": s.default, "file": s.file, "help": s.help, "choices": list(s.choices),
                 "source": self._sources.get(p, "default"), "overridden": p in self._sources, "modified": times[s.file],
                 "restart": s.restart, "restart_pending": s.restart and self._boot[p] != self.get(p), "free": s.free,
                 "problems": [x["message"] for x in self.problems if x["file"] == s.file and p in x["message"]]} for p, s in SETTINGS.items()]

    def source(self, path: str) -> str:
        return self._sources.get(".".join(path.split(".")[:2]), "default")

    # Folders
    @property
    def db_path(self) -> Path:
        return self.home / "castellan.db"

    @property
    def workspace(self) -> Path:
        custom = self.get("agent.workspace")
        return Path(custom).expanduser() if custom else self.home / "workspace"

    def dir(self, name: str) -> Path:
        path = self.log_dir if name == "logs" else self.home / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def ensure_dirs(self) -> None:
        for path in (self.config_dir, self.home, self.log_dir):
            path.mkdir(parents=True, exist_ok=True)
            os.chmod(path, 0o700)
        for name in ("artifacts", "skills", "logs", "backups", "browser", "run", "conversations", "projects", "secrets"):
            self.dir(name)
        os.chmod(self.home / "secrets", 0o700)
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.migrate_files()
        self.ensure_files()
        self._stamp = self._mtimes()
        self.remember("setup")


def _at(data: dict, path: str, default: Any = None) -> Any:
    node: Any = data
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node
