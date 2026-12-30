import asyncio
import json
import os
import shutil
import stat
import sys
import zlib
from pathlib import Path

import pytest

from castellan.app import App
from castellan.config import Config
from castellan.providers.base import (EMBED, IMAGE_GEN, STRUCTURED, TEXT, TOOLS, VISION, AgentResult, Health, ModelInfo, Provider,
                                      ProviderError)


class FakeProvider(Provider):
    """Runs a test-supplied coroutine instead of a model."""

    def __init__(self, name, handler=None, caps=(TEXT, TOOLS, STRUCTURED, VISION), models=("default", "haiku"), billing="local", paid=False):
        self.name, self.handler, self.billing = name, handler, billing
        self._models = [ModelInfo(name, m, set(caps), paid=paid) for m in models]
        self.state = Health(True, "fake")
        self.keeps_sessions = name in ("claude", "chatgpt")
        self.calls = []

    async def health(self):
        return self.state

    async def models(self):
        return self._models

    async def run_agent(self, req):
        self.calls.append(req)
        out = self.handler(req) if self.handler else "ok"
        out = await out if asyncio.iscoroutine(out) else out
        return out if isinstance(out, AgentResult) else default_answer(req, out)

    async def generate_image(self, model, prompt):
        self.calls.append(prompt)
        return AgentResult("Generated 1 image", images=[("image/png", b"\x89PNG fake")], cost_usd=0.02)


class FakeEmbed(FakeProvider):
    """Bag-of-words vectors: texts that share words are similar."""

    def __init__(self):
        super().__init__("local", caps=(EMBED,), models=("bow",))

    async def embed(self, model, texts):
        out = []
        for text in texts:
            v = [0.0] * 256
            for word in text.lower().replace(".", " ").replace(",", " ").split():
                v[zlib.crc32(word.encode()) % 256] += 1.0
            out.append(v if any(v) else [1.0] + [0.0] * 255)
        return out


def default_answer(req, out):
    """Plain text answers planning and verification requests sensibly, so tests script only what they care about."""
    text = out if isinstance(out, str) else json.dumps(out)
    structured = out if isinstance(out, dict) else None
    if req.schema and structured is None:
        if "steps" in req.schema["properties"]:
            structured = {"title": "Planned", "steps": ["Do it"], "success_criteria": ["It is done"]}
        elif "achieved" in req.schema["properties"]:
            structured = {"achieved": True, "evidence": ["seen"], "gaps": []}
        else:
            structured = {"operations": []}
    return AgentResult(text, structured=structured, session_id="s1", input_tokens=1, output_tokens=1)


STAND_IN = """#!/bin/sh
echo "$(basename "$0") $*" >> "{calls}"
exit 97
"""


def stand_ins(folder: Path, calls: Path) -> Path:
    """Programs that control services, replaced by ones that only write down how they were called."""
    folder.mkdir()
    for name in ("systemctl", "launchctl"):
        (folder / name).write_text(STAND_IN.format(calls=calls))
    (folder / "sudo").write_text('#!/bin/sh\nexec "$@"\n')  # the real one may look for programs in its own PATH
    for tool in folder.iterdir():
        tool.chmod(0o755)
    return folder


@pytest.fixture(autouse=True)
def no_real_service(tmp_path_factory, monkeypatch):
    """The suite also runs on machines where Castellan is installed, by hand and for self-updates. It once stopped the live service.
    So no test finds the real programs, and a call other than asking for the state fails the test, even if the caller ignored the error."""
    folder = tmp_path_factory.mktemp("services")
    calls = folder / "calls"
    monkeypatch.setenv("PATH", f"{stand_ins(folder / 'bin', calls)}:{os.environ['PATH']}")
    yield
    made = [c for c in (calls.read_text().splitlines() if calls.exists() else []) if not c.startswith(("systemctl is-active", "launchctl print"))]
    assert not made, f"unexpected service control: {made}"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CASTELLAN_HOME", str(tmp_path / "home"))
    for key in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CASTELLAN_DISCORD_TOKEN", "CASTELLAN_TELEGRAM_TOKEN", "CASTELLAN_OPENROUTER_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path / "home"


@pytest.fixture
async def make_app(home):
    """Start an app with fake providers. Call it again on the same home to simulate a restart."""
    apps = []

    async def make(handler=None, start=True, **extra):
        providers = {"claude": FakeProvider("claude", handler, billing="subscription"), "local": FakeEmbed(), **extra}
        app = App.create(home, providers=providers)
        app.configure({"limits.retry_backoff_s": 0, "limits.min_free_memory_mb": 0}, "test")
        apps.append(app)
        if start:
            await app.start(interfaces=False)
        return app

    yield make
    for app in apps:
        try:
            await app.stop()
        except Exception:
            pass


async def wait_state(app, task_id, *states, timeout=10):
    async with asyncio.timeout(timeout):
        while (task := app.orchestrator.get(task_id))["state"] not in states:
            await asyncio.sleep(0.01)
    return task


def fake_program(folder, name):
    """Install the stand-in for a provider's program and return its path."""
    folder.mkdir(exist_ok=True)
    script = folder / name
    shutil.copy(Path(__file__).parent / f"fake_{'claude' if name == 'claude' else 'codex'}.py", folder / "fake.py")
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{folder / "fake.py"}" "$@"\n')  # a shebang cannot hold spaces
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


@pytest.fixture
def fake_codex(tmp_path, home):
    from castellan.providers.chatgpt import ChatGPTProvider

    folder = tmp_path / "codexbin"
    cfg = Config(home, {"chatgpt": {"command": str(fake_program(folder, "codex"))}})
    cfg.ensure_dirs()

    class Cli:
        provider = ChatGPTProvider(cfg)

        @staticmethod
        def scenario(**values):
            (folder / "scenario.json").write_text(json.dumps(values))
            Cli.provider.forget()

        @staticmethod
        def last():
            return json.loads((folder / "last_run.json").read_text())

    Cli.cfg, Cli.folder = cfg, folder
    return Cli


@pytest.fixture
def fake_cli(tmp_path, home):
    """A ClaudeProvider wired to the fake CLI, plus a function that sets its scenario."""
    from castellan.providers.claude import ClaudeProvider

    folder = tmp_path / "bin"
    script = fake_program(folder, "claude")
    cfg = Config(home, {"claude": {"command": str(script)}})
    cfg.ensure_dirs()

    class Cli:
        provider = ClaudeProvider(cfg)

        @staticmethod
        def scenario(**values):
            (folder / "scenario.json").write_text(json.dumps(values))
            Cli.provider._auth = Cli.provider._blocked = None

        @staticmethod
        def last():
            return json.loads((folder / "last_run.json").read_text())

        pid = folder / "pid"

    Cli.cfg = cfg
    return Cli
