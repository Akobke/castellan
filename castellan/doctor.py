"""`castellan doctor`: checks everything the agent depends on and says how to fix what is missing."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import urllib.request
from pathlib import Path

from . import container
from .browser import DRIVER
from .surface import PLATFORMS
from .config import Config
from .db import MIGRATIONS, Database
from .providers import build

MIN_CLAUDE = (2, 1, 259)  # first version with --permission-prompts
OK, WARN, FAIL = "ok", "warn", "fail"


def _service() -> tuple[str, str]:
    if container.inside():
        return OK, "container; Docker starts it again when it ends"
    if platform.system() == "Darwin":
        done = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/com.castellan.agent"], capture_output=True, text=True)
        return (OK, "launchd agent is loaded") if done.returncode == 0 else (WARN, "launchd agent is not installed (run ./install.sh)")
    if not shutil.which("systemctl"):
        return WARN, "systemd was not found"
    state = subprocess.run(["systemctl", "is-active", "castellan"], capture_output=True, text=True).stdout.strip()
    return (OK, "systemd service is active") if state == "active" else (WARN, f"systemd service is {state or 'not installed'}")


async def checks(cfg: Config) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []

    def add(name: str, status: str, detail: str) -> None:
        out.append((name, status, detail))

    add("Python", OK if sys.version_info >= (3, 11) else FAIL, platform.python_version())
    for tool, need in (("git", FAIL), ("bash", FAIL), ("node", WARN), ("docker", WARN)):
        add(tool, OK if shutil.which(tool) else need, shutil.which(tool) or ("required" if need == FAIL else "optional, not found"))

    writable = cfg.home.exists() and os.access(cfg.home, os.W_OK)
    add("Data folder", OK if writable else FAIL, f"{cfg.home}{'' if writable else ' is missing or not writable (run castellan init)'}")
    add("Configuration", FAIL if cfg.problems else OK, "; ".join(f"{p['file']}: {p['message']}" for p in cfg.problems) or str(cfg.config_dir))
    env = cfg.secrets.path
    if env.exists():
        mode = env.stat().st_mode & 0o777
        add("Secrets file", OK if mode & 0o077 == 0 else FAIL, f"mode {mode:o}{'' if mode & 0o077 == 0 else f'; run chmod 600 {env}'}")
    db = None
    if cfg.db_path.exists():
        try:
            db = Database(cfg.db_path)
            version, state = db.scalar("PRAGMA user_version"), db.scalar("PRAGMA quick_check")
            add("Database", OK if state == "ok" and version == len(MIGRATIONS) else FAIL, f"schema v{version}, integrity {state}")
        except sqlite3.Error as exc:
            add("Database", FAIL, str(exc))
    else:
        add("Database", FAIL, "not initialized (run castellan init)")
        return out  # checking the providers would already create folders

    providers = build(cfg, db)
    claude = providers["claude"]
    binary = claude.binary()
    if binary:
        text = subprocess.run([binary, "--version"], capture_output=True, text=True, env=claude.env()).stdout
        found = tuple(map(int, m.groups())) if (m := re.search(r"(\d+)\.(\d+)\.(\d+)", text)) else (0,)
        add("Claude Code CLI", OK if found >= MIN_CLAUDE else FAIL, f"{text.strip()}{'' if found >= MIN_CLAUDE else '; run claude update'}")
    present = sorted(k for k in os.environ if k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "OPENAI_API_KEY", "CODEX_API_KEY"))
    add("API billing guard", OK, f"{', '.join(present)} set in this shell; Castellan removes it before calling Claude or Codex" if present else "no API credentials in the environment")
    ready = False
    for name, provider in providers.items():
        if name in ("claude", "chatgpt", "ollama") and not cfg.get(f"{name}.enabled"):
            add(f"Provider {name}", WARN, "disabled")
            continue
        health = await provider.health()
        ready = ready or (health.ok and name in ("claude", "chatgpt", "ollama", "openrouter"))
        add(f"Provider {name}", OK if health.ok else FAIL if name == "claude" else WARN, health.detail)
    add("Usable model", OK if ready else FAIL, "yes" if ready else "no provider can answer; sign in to Claude or ChatGPT, or start Ollama")
    for provider in providers.values():
        await provider.close()

    add("Browser", *await _browser())

    await _discord(cfg, add)
    await _telegram(cfg, add)
    _mcp(cfg, add)
    _servers(cfg, db, add)

    if not cfg.secrets.get("DASHBOARD_PASSWORD_HASH"):
        add("Dashboard password", FAIL, "run castellan set-password")
    host, port = container.dashboard_address(cfg)

    def probe():
        with urllib.request.urlopen(f"http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}/api/session", timeout=5) as response:
            return response.status

    try:
        await asyncio.to_thread(probe)
        add("Dashboard", OK, f"answering on http://{host}:{port}")
    except Exception:
        add("Dashboard", WARN, f"not answering on http://{host}:{port} (is the service running?)")
    add("Service", *_service())
    if db:
        db.close()
    return out


async def _browser() -> tuple[str, str]:
    if container.inside():
        missing = "use the image variant with a browser (docs/DOCKER.md)"
    else:
        missing = "run: .venv/bin/playwright install --with-deps chromium"
    if not importlib.util.find_spec("playwright"):
        return WARN, missing
    from playwright.async_api import async_playwright

    try:
        async with async_playwright() as pw:
            full = Path(pw.chromium.executable_path)  # <browsers>/chromium-<number>/...; the image has only the version without a window
    except Exception:  # its driver is a program of its own, and says only that the connection closed
        return WARN, f"Playwright does not start. {DRIVER}, then {missing}"
    found = full.exists() or any(any(folder.glob("chromium_headless_shell-*")) for folder in full.parents[1:4])
    return (OK, "Chromium is installed") if found else (WARN, missing)


def _mcp(cfg: Config, add) -> None:
    """Outside MCP servers, as the running agent sees them. Starts none of them; `castellan mcp test` does."""
    from . import mcp_client

    states = {s["name"]: s for s in mcp_client.running_state(cfg) or []}
    for name, conf in cfg.get("mcp.servers").items():
        conf, state = mcp_client.settings(conf), states.get(name)
        if not conf["enabled"]:
            continue
        wanted = [v["secret"] for part in ("env", "headers") for v in conf[part].values() if isinstance(v, dict)]
        if missing := [s for s in wanted if not cfg.secrets.get(s)]:
            add(f"MCP server {name}", FAIL, f"castellan set-secret {missing[0]}")
        elif conf["transport"] == "stdio" and not shutil.which(conf["command"], path=mcp_client.child_env()["PATH"]):
            add(f"MCP server {name}", FAIL, f"the program {conf['command']} was not found")
        elif not state:
            add(f"MCP server {name}", WARN, f"not connected, because the agent is not running; try castellan mcp test {name}")
        elif state["state"] != "ready":
            add(f"MCP server {name}", WARN, state["error"] or "still starting")
        else:
            offered = sum(bool(t["offered_as"]) for t in state["tools"])
            add(f"MCP server {name}", OK if offered else WARN, f"connected, {offered} of {len(state['tools'])} tools offered" + ("" if offered else "; name some in allow_tools"))
    if cfg.get("mcp.servers") and (without := mcp_client.agents_without_group(cfg)):
        add("MCP tools", WARN, f"not used by {', '.join(without)}: their files were edited before; add mcp to the line `tools: [...]` in agents/<name>.yaml")


def _servers(cfg: Config, db, add) -> None:
    """Other servers, as far as it is known. Connects to none of them; `castellan servers test` does."""
    from .servers import MISSING, Servers

    known = Servers(cfg, db)
    active = {name: conf for name, conf in known.all().items() if conf["enabled"]}
    if active and not shutil.which("ssh"):
        add("Other servers", FAIL, MISSING)
        return
    for name, conf in active.items():
        state = known.state(name)
        if not conf["host_key"]:
            add(f"Server {name}", WARN, f"its identity is not confirmed: castellan servers trust {name}")
        elif not state:
            add(f"Server {name}", WARN, f"not tried yet: castellan servers test {name}")
        else:
            add(f"Server {name}", OK if state["ok"] else WARN, "worked when it was last used" if state["ok"] else state["error"])


async def _discord(cfg: Config, add) -> None:
    """Token, owner, server membership and permissions, read from Discord's API. Changes nothing."""
    from .discord_workspace import PERMISSIONS, permissions

    token, owner, guild = cfg.secrets.get("DISCORD_TOKEN"), cfg.get("access.owner_id"), cfg.get("discord.guild_id")
    if others := [label for name, (label, ready) in PLATFORMS.items() if name != "discord" and ready(cfg)]:
        if not token and not PLATFORMS["discord"][1](cfg):
            add("Discord", OK, f"not used; you talk through {', '.join(others)}")
            return
    if not token or not owner:
        add("Discord", WARN, "not configured: " + ("bot token missing (castellan set-secret DISCORD_TOKEN)" if not token else "owner id missing (castellan set-owner <id>)"))
        return

    def ask(path: str):
        request = urllib.request.Request(f"https://discord.com/api/v10/{path}", headers={"Authorization": f"Bot {token}", "User-Agent": "DiscordBot (castellan, 0.1)"})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)

    try:
        add("Discord token", OK, f"valid for {(await asyncio.to_thread(ask, 'users/@me'))['username']}")
    except Exception as exc:
        add("Discord token", FAIL, f"check failed: {exc}")
        return
    for ident in dict.fromkeys([owner, *cfg.get("access.accounts")]):
        what = "Discord owner" if ident == owner else "Discord account"
        try:
            person = await asyncio.to_thread(ask, f"users/{ident}")
            add(what, OK if not person.get("bot") else FAIL, f"{ident} is {person['username']}, with full access")
        except Exception:
            add(what, FAIL, f"{ident} is not a Discord user")
    if not guild:
        add("Discord server", WARN, "discord.guild_id is not set; only your direct messages work")
        return
    try:
        info = await asyncio.to_thread(ask, f"guilds/{guild}")
        me = await asyncio.to_thread(ask, f"guilds/{guild}/members/{(await asyncio.to_thread(ask, 'users/@me'))['id']}")
        have = 0
        for role in info["roles"]:
            if role["id"] in me["roles"] or role["id"] == str(guild):
                have |= int(role["permissions"])
        missing = [] if have & 8 else [p.replace("_", " ") for p in PERMISSIONS if not have & getattr(type(permissions()), p).flag]
        add("Discord server", OK if not missing else FAIL, f"{info['name']}" + (f", missing permissions: {', '.join(missing)}" if missing else ", all permissions granted"))
    except Exception as exc:
        add("Discord server", FAIL, f"the bot is not in server {guild} ({exc}); invite it with the link from castellan discord-invite")


async def _telegram(cfg: Config, add, transport=None) -> None:
    """Token, pairing and settings of the bot, read from Telegram. Fetches no messages, so the running agent is not disturbed."""
    from .telegram_api import Api, TelegramError

    token = cfg.secrets.get("TELEGRAM_TOKEN")
    if not token or not cfg.get("telegram.enabled"):
        add("Telegram", OK, "not used" if not token else "turned off (telegram.enabled)")
        return
    api = Api(token, transport)
    try:
        me = await api.call("getMe", wait=10)
        hook = await api.call("getWebhookInfo", wait=10)
    except TelegramError as exc:
        add("Telegram token", FAIL, "the bot token was rejected; store it again with castellan set-secret TELEGRAM_TOKEN" if exc.code in (401, 404) else f"check failed: {exc}")
        return
    finally:
        await api.close()
    add("Telegram token", OK, f"valid for @{me.get('username')}")
    owner = cfg.get("access.telegram_id")
    add("Telegram owner", OK if owner else WARN, f"{owner}, with full access" if owner else "nobody is paired, so nobody is answered; run castellan telegram-pair")
    if hook.get("url"):
        add("Telegram bot", FAIL, "another service receives this bot's messages through a webhook; use a bot of its own for Castellan")
    elif me.get("can_join_groups"):
        add("Telegram bot", WARN, "others can add it to groups, where it stays silent; turn that off in @BotFather with /setjoingroups")
    else:
        add("Telegram bot", OK, "cannot be added to groups")


def run(cfg: Config, as_json: bool = False) -> int:
    results = asyncio.run(checks(cfg))
    if as_json:
        print(json.dumps([{"check": n, "status": s, "detail": d} for n, s, d in results], indent=2))
    else:
        marks = {OK: "\033[32m✓\033[0m", WARN: "\033[33m!\033[0m", FAIL: "\033[31m✗\033[0m"}
        for name, status, detail in results:
            print(f" {marks[status]} {name:<20} {detail}")
    return 1 if any(s == FAIL for _, s, _ in results) else 0
