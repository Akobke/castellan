"""Every setting: where it lives, its default, what it does, and how it is checked.

This is the only place where defaults are defined. It drives file validation, the commented
templates in the configuration folder, the dashboard editor and docs/CONFIGURATION.md.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from .surface import PLATFORMS

CATEGORIES = ("conversation", "reasoning", "coding", "infrastructure", "research", "image_generation", "image_analysis", "embeddings",
              "classification", "background")
PROVIDERS = ("claude", "chatgpt", "anthropic", "ollama", "openrouter", "local")
EVENTS = ("task_completed", "task_failed", "task_blocked", "needs_input", "approval", "system", "scheduled", "discovery", "provider", "self_update", "digest", "decision")
SEVERITIES = ("low", "normal", "high", "critical")
APPROVABLE = ("delete_channel", "archive_conversation", "archive_project", "self_update", "metered_provider")

# What a project, conversation or task may set for itself. Security, billing and host settings are not in this list.
OVERRIDABLE = ("routing.default", "routing.fallback", "claude.effort", "orchestration.plan", "orchestration.verify", "notifications.progress",
               "limits.max_turns", "limits.max_revisions")

Check = Callable[[Any], str]  # returns a problem, or "" when the value is fine


@dataclass(frozen=True)
class Setting:
    path: str
    default: Any
    file: str
    help: str
    choices: tuple = ()
    low: float = 0
    high: float | None = None
    restart: bool = False
    free: bool = False  # a map with keys chosen by the owner
    check: Check | None = None


def model_ref(ref: Any) -> str:
    if ref in ("", "auto"):
        return ""
    if not isinstance(ref, str) or ref.split("/")[0] not in PROVIDERS:
        return f"'{ref}' is not a model; use <provider>/<model> with a provider of {', '.join(PROVIDERS)}"
    return ""


def _policies(value: dict) -> str:
    for name, refs in value.items():
        if name not in CATEGORIES:
            return f"unknown kind of work '{name}'; choose from {', '.join(CATEGORIES)}"
        if not isinstance(refs, list):
            return f"{name} must be a list of models"
        for ref in refs:
            if problem := model_ref(ref):
                return problem
            if str(ref).startswith("anthropic"):
                return "anthropic (API billing) is only used when you select it yourself, never by a policy"
    return ""


def _preferred(value: dict) -> str:
    return next((f"unknown kind of work '{k}'" for k in value if k not in CATEGORIES), "")


def _subset(allowed: tuple) -> Check:
    return lambda value: next((f"'{v}' is not possible here; choose from {', '.join(allowed)}" for v in value if v not in allowed), "")


def _platforms(value: list) -> str:
    if not value:
        return "name at least one chat platform"
    return next((f"'{v}' is not a chat platform; choose from {', '.join(PLATFORMS)}" for v in value if v not in PLATFORMS), "")


def _ids(value: list) -> str:
    return next((f"'{v}' is not a Discord ID" for v in value if not re.fullmatch(r"\d{5,20}", str(v))), "")


def _identifier(value: Any) -> str:
    return "" if value == 0 or re.fullmatch(r"\d{5,20}", str(value)) else "a Discord ID is a long number"


def _layout(value: list) -> str:
    seen = set()
    for group in value:
        if not isinstance(group, dict) or not isinstance(group.get("category"), str) or not isinstance(group.get("channels", []), list):
            return "each entry needs a category name and a list of channels"
        for channel in group.get("channels", []):
            if not isinstance(channel, dict) or not re.fullmatch(r"[a-z0-9-]{1,90}", str(channel.get("name", ""))):
                return "channel names use lowercase letters, digits and hyphens"
            if channel["name"] in seen:
                return f"channel {channel['name']} appears twice"
            seen.add(channel["name"])
    return ""


def _channel_name(value: str) -> str:
    return "" if re.fullmatch(r"[a-z0-9-]{0,90}", value) else "channel names use lowercase letters, digits and hyphens"


def _naming(value: dict) -> str:
    for key, pattern in value.items():
        if key not in ("project", "task", "research", "ops", "conversation"):
            return f"unknown kind '{key}'"
        if "{slug}" not in str(pattern):
            return f"{key} must contain {{slug}}"
    return ""


def _routes(value: dict) -> str:
    for event, targets in value.items():
        if event not in EVENTS:
            return f"unknown event '{event}'; choose from {', '.join(EVENTS)}"
        for target in targets if isinstance(targets, list) else [None]:
            if not isinstance(target, str) or not re.fullmatch(r"dm|thread|#[a-z0-9-]+", target):
                return f"{event}: targets are dm, thread or #channel-name"
    return ""


def _hours(value: str) -> str:
    return "" if not value or re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d", value) else "write quiet hours like 22:00-07:00"


def _clock(value: str) -> str:
    return "" if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value) else "write a time like 08:00"


def _zone(value: str) -> str:
    from zoneinfo import ZoneInfo

    try:
        return "" if not value or ZoneInfo(value) else ""
    except Exception:
        return f"unknown time zone '{value}'"


def _weights(value: dict) -> str:
    keys = {"semantic", "keyword", "recency", "importance"}
    return "" if set(value) <= keys and all(isinstance(v, (int, float)) for v in value.values()) else f"weights are numbers for {', '.join(sorted(keys))}"


# Outside MCP servers (tools/mcp.yaml)
MCP_SERVER: dict[str, tuple[Any, str]] = {
    "enabled": (True, "false disconnects the server and removes its tools."),
    "transport": ("", "stdio starts a program on this machine, http connects to an address (Streamable HTTP). Required."),
    "command": ("", "stdio: the program to start. It runs with the agent's rights."),
    "args": ([], "stdio: its arguments."),
    "env": ({}, "stdio: variables for the program, which otherwise gets only a few such as HOME and PATH. A value is text or {secret: MCP_NAME}."),
    "url": ("", "http: the address."),
    "headers": ({}, "http: headers. A value is text, {secret: MCP_NAME}, or {secret: MCP_NAME, prefix: \"Bearer \"}."),
    "timeout_s": (120, "Time limit of one call."),
    "allow_tools": ([], "Tools that agents may use, by the server's own names. Empty means none, \"*\" means all."),
    "deny_tools": ([], "Tools to leave out, even if they are allowed."),
    "repeatable": ([], "Tools that only look something up, though the server does not say so. Others are not repeated when a task is resumed."),
}
SECRET_NAME = re.compile(r"MCP_[A-Z0-9_]{1,40}")
_CREDENTIAL = re.compile(r"(?i)(^|[_-])(token|secret|passwd|password|key|apikey|credentials?|authorization|cookie|pat)$")


def _near(host: str) -> bool:
    """This machine or the local network, where an address without TLS is usual."""
    import ipaddress

    try:
        address = ipaddress.ip_address(host)
        return address.is_private or address.is_loopback
    except ValueError:
        return "." not in host or host.endswith((".local", ".lan", ".internal", ".home.arpa", ".localhost"))


def _mcp_value(name: str, value: Any) -> str:
    """Check one variable or header."""
    if isinstance(value, dict):
        if set(value) - {"secret", "prefix"} or not SECRET_NAME.fullmatch(str(value.get("secret", ""))) or not isinstance(value.get("prefix", ""), str):
            return f"{name} must be text or {{secret: MCP_NAME}}, with capital letters, digits and _"
        value = value.get("prefix", "")
    elif not isinstance(value, str):
        return f"{name} must be text; put numbers and true or false in quotes"
    elif value and _CREDENTIAL.search(name):
        return f"{name} looks like a credential; store it with `castellan set-secret MCP_NAME` and write {{secret: MCP_NAME}}"
    return f"{name} must be one line" if any(ord(c) < 32 for c in value) else ""


def _mcp_server(conf: Any) -> str:
    from urllib.parse import parse_qsl, urlsplit

    if not isinstance(conf, dict):
        return "needs settings"
    for key, value in conf.items():
        if key not in MCP_SERVER:
            return f"has the unknown setting {key}; choose from {', '.join(MCP_SERVER)}"
        default = MCP_SERVER[key][0]
        if isinstance(value, bool) != isinstance(default, bool) or not isinstance(value, (int, float) if isinstance(default, int) else type(default)):
            return f"{key} has the wrong type"
        if isinstance(default, list) and not all(isinstance(v, str) for v in value):
            return f"{key} must be a list of texts; put numbers in quotes"
    kind = conf.get("transport", "")
    if kind not in ("stdio", "http"):
        return "transport must be stdio or http"
    if not 1 <= conf.get("timeout_s", 120) <= 3600:
        return "timeout_s must be between 1 and 3600"
    if wrong := [k for k in (("url", "headers") if kind == "stdio" else ("command", "args", "env")) if conf.get(k)]:
        return f"{wrong[0]} does not belong to the transport {kind}"
    for name, value in {**conf.get("env", {}), **conf.get("headers", {})}.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*" if kind == "stdio" else r"[A-Za-z0-9-]+", str(name)):
            return f"'{name}' is not a possible name"
        if problem := _mcp_value(name, value):
            return problem
    if kind == "stdio":
        args = conf.get("args", [])
        for i, arg in enumerate(args):
            name, _, value = arg.partition("=")
            if name.startswith("-") and _CREDENTIAL.search(name) and (value or (i + 1 < len(args) and not args[i + 1].startswith("-"))):
                return f"the argument {name} looks like a credential, which every user of the machine could see; pass it in env as {{secret: MCP_NAME}}"
        return "" if conf.get("command", "").strip() else "command is missing"
    try:
        url = urlsplit(conf.get("url", ""))
        host = url.hostname or ""
        url.port  # noqa: B018  (raises for a wrong one)
    except ValueError:
        return "url is not an address"
    if url.scheme not in ("http", "https") or not host:
        return "url must start with https:// or http://"
    if url.username or url.password or any(_CREDENTIAL.search(k) for k, _ in parse_qsl(url.query)):
        return "url contains a credential; send it in headers as {secret: MCP_NAME}"
    if url.scheme == "http" and not _near(host) and any(isinstance(v, dict) for v in conf.get("headers", {}).values()):
        return "url must start with https://, because a credential is sent there"
    return ""


def _mcp_servers(value: dict) -> str:
    for name, conf in value.items():
        if not re.fullmatch(r"(?=.{1,20}$)[a-z][a-z0-9]*(-[a-z0-9]+)*", str(name)):
            return f"'{name}': server names have up to 20 lowercase letters, digits and single hyphens"
        if problem := _mcp_server(conf):
            return f"{name}: {problem}"
    return ""


# Other servers over SSH (tools/servers.yaml)
SERVER: dict[str, tuple[Any, str]] = {
    "address": ("", "Host name or IP address. Required."),
    "port": (22, "SSH port."),
    "user": ("castellan", "The account there."),
    "rights": ("look", "look = an account that cannot become root; ask = every command waits for your approval; full = commands run at once."),
    "agents": (["*"], "Agents that may use it, by name. \"*\" means all that may use the shell."),
    "host_key": ("", "The server's public key, once you confirmed its fingerprint. Without it there is no connection."),
    "enabled": (True, "false keeps the settings but does not connect."),
    "note": ("", "What it is for. The agents read this."),
}


def _servers(value: dict) -> str:
    import ipaddress

    for name, conf in value.items():
        if not re.fullmatch(r"(?=.{1,20}$)[a-z][a-z0-9]*(-[a-z0-9]+)*", str(name)):
            return f"'{name}': server names have up to 20 lowercase letters, digits and single hyphens"
        if not isinstance(conf, dict):
            return f"{name} needs settings"
        for key, given in conf.items():
            if key not in SERVER:
                return f"{name} has the unknown setting {key}; choose from {', '.join(SERVER)}. Keys and passwords do not belong here"
            if type(given) is not type(SERVER[key][0]):
                return f"{name}: {key} has the wrong type"
        address = conf.get("address", "")
        try:
            ipaddress.ip_address(address)
        except ValueError:
            if not re.fullmatch(r"(?=.{1,253}$)[A-Za-z0-9_]([A-Za-z0-9_-]*[A-Za-z0-9_])?(\.[A-Za-z0-9_]([A-Za-z0-9_-]*[A-Za-z0-9_])?)*", address):
                return f"{name}: address must be a host name or an IP address, without a port or a user"
        if not 1 <= conf.get("port", 22) <= 65535:
            return f"{name}: port must be between 1 and 65535"
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,31}", conf.get("user", "castellan")):
            return f"{name}: user is not a possible account name"
        if conf.get("rights", "look") not in ("look", "ask", "full"):
            return f"{name}: rights must be look, ask or full"
        if conf.get("rights", "look") == "look" and conf.get("user") == "root":
            return f"{name}: root can do everything, so its rights cannot be look"
        if not all(isinstance(a, str) and re.fullmatch(r"\*|[a-z][a-z0-9-]{1,30}", a) for a in conf.get("agents", [])):
            return f"{name}: agents must be a list of agent names, or \"*\""
        if conf.get("host_key") and not re.fullmatch(r"(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)) [A-Za-z0-9+/]{40,}={0,2}", conf["host_key"]):
            return f"{name}: host_key is not a public key"
        if len(conf.get("note", "")) > 300 or any(ord(c) < 32 for c in conf.get("note", "")):
            return f"{name}: note must be one line with up to 300 characters"
    return ""


def _pages(value: dict) -> str:
    wrong = [v for v in value.values() if v not in PAGES]
    return f"has unknown pages: {', '.join(map(str, wrong))}" if wrong else ""


LAYOUT = [
    {"category": "GENERAL", "channels": [
        {"name": "general", "topic": "Talk with the agent. Mention it to get its attention."},
        {"name": "quick-questions", "topic": "Short questions. Anything longer moves to a thread."},
        {"name": "announcements", "topic": "News."}]},
    {"category": "PROJECTS", "channels": []},
    {"category": "OPERATIONS", "access": "owner", "channels": [
        {"name": "system-status", "topic": "Health of the agent and its host. Edited in place."},
        {"name": "task-activity", "topic": "The task board. Edited in place."},
        {"name": "alerts", "topic": "Problems and things that need a decision."},
        {"name": "scheduled-jobs", "topic": "The schedule and the last results. Edited in place."}]},
    {"category": "AGENTS", "access": "owner", "channels": [
        {"name": "thinking", "topic": "What the agent is thinking while it works."},
        {"name": "agent-activity", "topic": "Agents that are running now. Edited in place."},
        {"name": "subagent-reports", "topic": "The latest results of subagents. Edited in place."}]},
    {"category": "KNOWLEDGE", "channels": [
        {"name": "research", "topic": "Research threads."},
        {"name": "notes", "topic": "Notes worth keeping, one thread per topic."},
        {"name": "ideas", "topic": "Ideas and suggestions, one thread per topic."},
        {"name": "decisions", "topic": "Decisions and their reasons."}]},
    {"category": "ARCHIVE", "channels": []},
]
PAGES = ("status", "board", "jobs", "agents", "reports")

_ROWS: dict[str, list[tuple]] = {
    "agent/preferences.yaml": [
        ("agent.name", "Castellan", "The agent's name."),
        ("agent.workspace", "", "Folder the agent works in. Empty means the workspace folder inside the data folder."),
    ],
    "security/access-control.yaml": [
        ("access.owner_id", 0, "The Discord user ID of your main account. Messages from the agent go there.", {"check": _identifier}),
        ("access.telegram_id", 0, "The user ID of your Telegram account, the only one that is answered there. Set it with castellan telegram-pair."),
        ("access.accounts", [], "IDs of your other Discord accounts. Each has the same full access as the main one, including this machine, so list only accounts that are yours.", {"check": _ids}),
    ],
    "security/policies.yaml": [
        ("approvals.required", ["delete_channel", "archive_project", "self_update", "metered_provider"],
         "Actions that wait for your approval. Enabling Anthropic API billing always asks and cannot be removed.", {"check": _subset(APPROVABLE)}),
        ("approvals.expire_hours", 72, "Unanswered approval requests are closed after this time.", {"low": 1}),
        ("overrides.locked", [], "Settings that projects, conversations and tasks may not override, for example routing.default.", {"check": _subset(OVERRIDABLE)}),
        ("self_update.enabled", True, "Let the agent propose changes to its own code."),
    ],
    "providers/providers.yaml": [
        ("claude.enabled", True, "Use Claude through the Claude Code CLI, signed in with your own plan."),
        ("claude.command", "claude", "The Claude Code command or its full path."),
        ("claude.models", ["default", "opus", "sonnet", "haiku"], "Models offered. Aliases follow the newest version; full model names work too."),
        ("claude.effort", "", "Reasoning effort. Empty keeps the default.", {"choices": ("", "low", "medium", "high", "xhigh", "max")}),
        ("claude.native_web", True, "Use Claude Code's own web search and page reader."),
        ("claude.allow_usage_credits", False, "Continue on pay-as-you-go usage credits when the plan's limit is reached. Off means wait for the reset."),
        ("claude.stop_at_utilization", 0.97, "Stop at this share of the limit when usage credits are on in your account.", {"low": 0.1, "high": 1}),
        ("chatgpt.enabled", True, "Use OpenAI models through the Codex CLI, signed in with your own ChatGPT plan."),
        ("chatgpt.command", "codex", "The Codex command or its full path."),
        ("chatgpt.effort", "", "Reasoning effort. Empty follows claude.effort, or the model's default.", {"choices": ("", "low", "medium", "high", "xhigh", "max")}),
        ("chatgpt.native_web", True, "Use OpenAI's own web search."),
        ("chatgpt.allow_credits", False, "Continue on credits you bought when the plan's included use is spent. Off means wait for the reset."),
        ("chatgpt.stop_at_utilization", 0.97, "Stop at this share of the limit when your ChatGPT account has credits.", {"low": 0.1, "high": 1}),
        ("anthropic.models", ["default", "opus", "sonnet", "haiku"], "Models offered with API billing. This provider stays off until you confirm it with /provider-enable-api."),
        ("anthropic.daily_limit_usd", 2.0, "API spending per day at most."),
        ("anthropic.monthly_limit_usd", 20.0, "API spending per month at most."),
        ("anthropic.run_limit_usd", 1.0, "API spending per agent run at most."),
        ("ollama.enabled", True, "Use local models through Ollama."),
        ("ollama.url", "http://127.0.0.1:11434", "Address of the Ollama server."),
        ("ollama.num_ctx", 16384, "Context size requested from local models.", {"low": 1024}),
        ("ollama.embedding_model", "", "Embedding model. Empty picks one that is installed."),
        ("ollama.preferred", {}, "Preferred local model per kind of work, for example coding: qwen3:8b.", {"free": True, "check": _preferred}),
        ("openrouter.enabled", False, "Use OpenRouter."),
        ("openrouter.url", "https://openrouter.ai/api/v1", "OpenRouter API address."),
        ("openrouter.daily_limit_usd", 1.0, "OpenRouter spending per day at most."),
        ("openrouter.monthly_limit_usd", 10.0, "OpenRouter spending per month at most."),
        ("openrouter.allowed_models", [], "Paid models that may be used, as patterns such as google/*. Free models are always allowed."),
        ("openrouter.blocked_models", ["anthropic/*"], "Models that are never used."),
        ("openrouter.preferred", {}, "Preferred OpenRouter model per kind of work.", {"free": True, "check": _preferred}),
        ("openrouter.image_estimate_usd", 0.10, "Assumed cost of an image before the real one is known."),
        ("openrouter.max_output_tokens", 4096, "Longest answer per call.", {"low": 256}),
    ],
    "providers/routing.yaml": [
        ("routing.default", "auto", "Global model choice. auto follows the policies; otherwise <provider>/<model>.", {"check": model_ref}),
        ("routing.policies", {
            "conversation": ["claude/default", "chatgpt/default", "ollama/auto", "openrouter/auto"], "reasoning": ["claude/default", "chatgpt/default", "ollama/auto", "openrouter/auto"],
            "coding": ["claude/default", "chatgpt/default", "ollama/auto", "openrouter/auto"], "infrastructure": ["claude/default", "chatgpt/default", "ollama/auto"],
            "research": ["claude/default", "chatgpt/default", "ollama/auto", "openrouter/auto"], "image_generation": ["openrouter/auto"],
            "image_analysis": ["claude/default", "chatgpt/default", "ollama/auto", "openrouter/auto"], "embeddings": ["ollama/auto", "local/auto"],
            "classification": ["claude/haiku", "ollama/auto", "chatgpt/default"], "background": ["claude/haiku", "ollama/auto", "chatgpt/default", "openrouter/auto"],
        }, "Models per kind of work, in order of preference.", {"free": True, "check": _policies}),
        ("routing.fallback", True, "Try the next model when one breaks or cannot do the work."),
        ("routing.fallback_categories", ["conversation", "classification", "background", "embeddings", "image_analysis"],
         "Kinds of background work that may move to another provider when a usage limit is reached. Other tasks are saved and wait for the reset.",
         {"check": _subset(CATEGORIES)}),
        ("routing.learned", False, "Reorder models by how often they succeeded, once there is enough history."),
        ("routing.learned_min_samples", 8, "Runs needed per model before learning applies.", {"low": 2}),
    ],
    "discord/discord.yaml": [
        ("discord.enabled", True, "Connect to Discord."),
        ("discord.guild_id", 0, "ID of the agent's own server. Every other server is ignored.", {"check": _identifier}),
        ("discord.private_server", True, "Only you read this server, so the agent uses your private memory, notes and decisions there. Turn it off if other people can read the channels."),
        ("discord.channel_ids", [], "Limit the agent to these channels and their threads. Empty means the whole server.", {"check": _ids}),
        ("discord.open_channel_ids", [], "Channels where every message is for the agent, without a mention.", {"check": _ids}),
        ("discord.respond_to_mentions", True, "Answer when mentioned."),
        ("discord.respond_to_replies", True, "Answer replies to the agent's messages."),
        ("discord.respond_in_threads", True, "Answer every message in threads the agent opened."),
        ("discord.prefix", "", "Also answer messages that start with this text, for example !c. Empty turns it off."),
        ("discord.task_threads", True, "Give each background task started in a server channel its own thread."),
        ("discord.stream_interval_s", 1.5, "Seconds between edits while an answer is being written.", {"low": 1}),
        ("discord.max_attachment_mb", 25, "Largest attachment that is read.", {"low": 1, "high": 500}),
        ("discord.presence", True, "Show what the agent is doing in its Discord status."),
    ],
    "telegram/telegram.yaml": [
        ("telegram.enabled", True, "Connect to Telegram once a bot token is stored."),
        ("telegram.stream_interval_s", 1.5, "Seconds between updates while an answer is being written.", {"low": 1}),
    ],
    "discord/workspace.yaml": [
        ("workspace.layout", LAYOUT, "Categories and channels created by /setup. access: owner hides a channel from everyone but your accounts. Existing channels are never duplicated.",
         {"check": _layout}),
        ("workspace.live_pages", {"system-status": "status", "task-activity": "board", "scheduled-jobs": "jobs", "agent-activity": "agents", "subagent-reports": "reports"},
         "Channels in which one message is kept up to date: status, board, jobs, agents or reports. Without discord.private_server, only in channels hidden from others.", {"free": True, "check": _pages}),
        ("workspace.thinking_channel", "thinking", "Channel in which you can follow what the agent is thinking while it works. Empty turns it off.", {"check": _channel_name}),
        ("workspace.projects_category", "PROJECTS", "Category for project channels."),
        ("workspace.archive_category", "ARCHIVE", "Category for archived project channels."),
        ("workspace.naming", {"project": "project-{slug}", "task": "task-{slug}", "research": "research-{slug}", "ops": "ops-{slug}", "conversation": "{slug}"},
         "Names of new channels and threads.", {"free": True, "check": _naming}),
    ],
    "discord/notifications.yaml": [
        ("notifications.routes", {
            "task_completed": ["thread"], "task_failed": ["thread"], "task_blocked": ["thread", "dm"], "needs_input": ["thread", "dm"], "approval": ["dm"],
            "system": ["#alerts"], "scheduled": ["dm"], "discovery": ["dm"], "provider": ["dm"], "self_update": ["dm"], "digest": ["dm"],
            "decision": ["#decisions"],
        }, "Where each event goes: dm, thread (where the work was requested) or #channel-name.", {"free": True, "check": _routes}),
        ("notifications.direct_messages", ["discord"], "Chat platforms on which you get direct messages. One that is not set up is replaced by one that is.", {"check": _platforms}),
        ("notifications.min_severity", "normal", "Leave out anything less important.", {"choices": SEVERITIES}),
        ("notifications.quiet_hours", "", "Hold notifications during these hours, for example 22:00-07:00. Critical ones still arrive.", {"check": _hours}),
        ("notifications.progress", "normal", "Progress in task threads: off, important (only problems and questions), normal, or detailed.",
         {"choices": ("off", "important", "normal", "detailed")}),
        ("notifications.progress_interval_s", 20, "Seconds between edits of a task's status message.", {"low": 5}),
        ("digest.enabled", False, "Send a daily digest."),
        ("digest.time", "08:00", "When the digest is sent.", {"check": _clock}),
    ],
    "tools/tools.yaml": [
        ("tools.disabled", [], "Tools no agent may use, by name."),
        ("tools.max_output_chars", 30000, "Longest tool output an agent sees; the rest goes to a file.", {"low": 2000}),
        ("tools.shell_timeout_s", 600, "Default time limit of a shell command.", {"low": 1}),
        ("browser.enabled", True, "Offer the browser tool."),
        ("browser.headless", True, "Hide the browser window."),
        ("browser.timeout_ms", 30000, "Time limit of one browser step.", {"low": 1000}),
    ],
    "tools/mcp.yaml": [
        ("mcp.servers", {}, "Outside MCP servers whose tools agents may use, by name. docs/MCP.md explains the entries.", {"free": True, "check": _mcp_servers}),
        ("mcp.start_timeout_s", 60, "Time a server gets to start and list its tools.", {"low": 1, "high": 600}),
        ("mcp.refresh_minutes", 15, "How often the list of tools is read again, for servers that do not announce changes. 0 never.", {"low": 0}),
    ],
    "tools/servers.yaml": [
        ("servers.hosts", {}, "Other servers that agents may use over SSH, by name. docs/SERVERS.md explains the entries.", {"free": True, "check": _servers}),
        ("servers.wait_minutes", 15, "How long an agent waits for your approval of a command before it goes on without it.", {"low": 1, "high": 600}),
    ],
    "memory/memory.yaml": [
        ("memory.enabled", True, "Use long-term memory."),
        ("memory.retrieve_limit", 8, "Memories added to a prompt at most.", {"low": 1}),
        ("memory.min_score", 0.18, "Leave out weaker matches.", {"high": 1}),
        ("memory.weights", {"semantic": 0.5, "keyword": 0.25, "recency": 0.1, "importance": 0.15}, "What counts when memories are ranked.",
         {"free": True, "check": _weights}),
        ("memory.half_life_days", 45, "After this time a memory's recency counts half.", {"low": 1}),
        ("memory.duplicate_similarity", 0.92, "Memories more alike than this are merged.", {"low": 0.5, "high": 1}),
        ("memory.archive_after_days", 120, "Archive unimportant memories that were never used.", {"low": 1}),
        ("memory.workflow_repeat_threshold", 3, "Similar tasks needed before the agent writes a skill.", {"low": 2}),
        ("learning.enabled", True, "After a larger task, let a model look whether it is worth a new skill or a better one."),
        ("learning.min_tool_calls", 8, "A task counts as larger from this many tool calls. One that a check sent back counts as well.", {"low": 1}),
        ("learning.reviews_per_day", 3, "Reviews in 24 hours at most. Each is one or two short model calls."),
        ("learning.approval", "outside", "Which skills written by the agent wait for your approval: outside = those from work with content from outside, always = all, never = none.",
         {"choices": ("outside", "always", "never")}),
        ("conversations.summarize_after_messages", 8, "Update a conversation's record after this many new messages.", {"low": 2}),
        ("conversations.summarize_idle_minutes", 15, "Also update it once the conversation has been quiet this long.", {"low": 1}),
        ("conversations.compact_idle_minutes", 30, "After this long without a message a chat is shortened: the next answer gets the summary and the last messages, not everything. 0 turns it off."),
        ("conversations.compact_keep_messages", 6, "Messages kept word for word when a chat is shortened.", {"low": 2, "high": 40}),
        ("conversations.recall_limit", 3, "Related earlier conversations added to a prompt at most."),
        ("conversations.archive_task_threads_hours", 48, "Archive the thread of a finished task after this time. 0 turns it off."),
        ("conversations.inactive_days", 30, "Suggest archiving conversations and projects that are quiet this long. 0 turns it off."),
        ("conversations.history_chars", 24000, "How much of a conversation a model without its own session sees.", {"low": 2000}),
    ],
    "tasks/tasks.yaml": [
        ("orchestration.plan", True, "Plan a task before starting."),
        ("orchestration.verify", True, "Have results checked by a second agent. Costs about one extra run per task."),
        ("limits.max_concurrent_tasks", 2, "Tasks at the same time.", {"low": 1}),
        ("limits.max_concurrent_chats", 2, "Conversations answered at the same time.", {"low": 1}),
        ("limits.max_concurrent_agents", 3, "Agents at the same time, subagents included.", {"low": 1}),
        ("limits.max_delegation_depth", 2, "Levels of delegation."),
        ("limits.max_subagents_per_task", 12, "Subagents per task."),
        ("limits.task_timeout_s", 14400, "Longest working time per task.", {"low": 1}),
        ("limits.chat_timeout_s", 1800, "Longest working time per answer.", {"low": 1}),
        ("limits.max_turns", 80, "Model turns per agent run (local models and OpenRouter).", {"low": 1}),
        ("limits.max_attempts", 3, "Attempts after an error.", {"low": 1}),
        ("limits.max_revisions", 2, "Corrections after a failed check."),
        ("limits.min_free_memory_mb", 300, "Hold new tasks while less memory than this is free."),
        ("limits.retry_backoff_s", 30, "First pause before another attempt. It grows with each one."),
        ("queue.max_claude_tasks", 2, "Tasks that use Claude at the same time.", {"low": 1}),
        ("queue.retry_unknown_reset_s", 1800, "How often to check a provider that did not say when its limit resets.", {"low": 300}),
        ("queue.expire_waiting_days", 14, "Fail tasks that waited longer than this for a provider. 0 keeps them forever."),
        ("queue.stale_task_days", 7, "Remind about tasks that are paused or wait for an answer this long. 0 turns it off."),
        ("queue.dm_summary", True, "Send one direct message when a limit pauses work and when it resumes."),
    ],
    "tasks/scheduling.yaml": [
        ("scheduler.timezone", "", "Time zone for schedules, quiet hours and the digest. Empty uses the host's.", {"check": _zone}),
        ("scheduler.tick_s", 5, "Seconds between looks at the schedule.", {"low": 1}),
        ("scheduler.missed_grace_s", 3600, "Recurring jobs missed by more than this are skipped."),
        ("heartbeat.enabled", True, "Check the host and providers regularly, without a model."),
        ("heartbeat.interval_s", 300, "Seconds between checks.", {"low": 30}),
        ("heartbeat.wake_interval_s", 14400, "Seconds between wake-ups for standing instructions.", {"low": 60}),
        ("heartbeat.max_wakes_per_day", 6, "Wake-ups per day at most."),
        ("heartbeat.consolidate_hour", 4, "Hour of the nightly maintenance.", {"high": 24}),
        ("heartbeat.disk_alert_percent", 90, "Warn when the disk is this full.", {"high": 100}),
        ("heartbeat.memory_alert_percent", 95, "Warn when memory is this full.", {"high": 100}),
        ("heartbeat.backup_keep", 7, "Nightly backups to keep.", {"low": 1}),
    ],
    "system/system.yaml": [
        ("dashboard.host", "127.0.0.1", "Address the dashboard listens on. 127.0.0.1 is this machine only; 0.0.0.0 is the whole network. Not used in a container, where the image decides.", {"restart": True}),
        ("dashboard.port", 8787, "Port of the dashboard.", {"low": 1, "high": 65535, "restart": True}),
        ("dashboard.session_hours", 72, "How long a dashboard sign-in lasts.", {"low": 1, "restart": True}),
        ("dashboard.allowed_hosts", [], "Extra host names under which the dashboard is reached."),
        ("retention.events_days", 30, "Keep task history this long.", {"low": 1}),
        ("retention.tool_calls_days", 60, "Keep the log of commands and tools this long.", {"low": 1}),
        ("retention.artifacts_days", 90, "Keep generated and uploaded files this long. Files saved to a project stay.", {"low": 1}),
        ("retention.logs_mb", 20, "Size of one log file; five older ones are kept.", {"low": 1, "restart": True}),
        ("retention.config_versions", 50, "Earlier versions kept per configuration file.", {"low": 1}),
    ],
}

SETTINGS: dict[str, Setting] = {
    row[0]: Setting(row[0], row[1], file, row[2], **(row[3] if len(row) > 3 else {})) for file, rows in _ROWS.items() for row in rows}
FILES = tuple(_ROWS)
# Settings of earlier versions. Files that still have them stay valid; the values do nothing.
RETIRED = {"access.members_enabled", "access.member_tools", "access.member_providers", "access.member_max_tasks", "access.member_daily_requests",
           "discord.private_member_threads"}


def problem_with(setting: Setting, value: Any) -> str:
    """Why a value does not fit, or an empty string."""
    default = setting.default
    if isinstance(default, bool):
        if not isinstance(value, bool):
            return "expects true or false"
    elif isinstance(default, (int, float)):
        if setting.check is _identifier:
            return _identifier(value)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return "expects a number"
        if value < setting.low or (setting.high is not None and value > setting.high):
            return f"must be {f'between {setting.low:g} and {setting.high:g}' if setting.high is not None else f'at least {setting.low:g}'}"
        if isinstance(default, int) and value != int(value):
            return "expects a whole number"
    elif not isinstance(value, type(default)):
        return f"expects {({str: 'text', list: 'a list', dict: 'a map'})[type(default)]}"
    if setting.choices and value not in setting.choices:
        return f"must be one of {', '.join(c or '(empty)' for c in setting.choices)}"
    return setting.check(value) if setting.check else ""


# Subagent files (agents/<name>.yaml)
AGENT_KEYS: dict[str, tuple[Any, str]] = {
    "description": ("", "What the agent is for. Other agents read this when they delegate."),
    "enabled": (True, "false hides the agent."),
    "category": ("", f"Kind of work, used for routing: {', '.join(CATEGORIES)}. Empty decides from the objective."),
    "model": ("", "Preferred <provider>/<model>. Empty follows the routing policies."),
    "tools": ([], "Tool groups the agent may use."),
    "deny_tools": ([], "Single tools to leave out, by name."),
    "instructions": ("", "The agent's own instructions, in Markdown."),
    "max_runtime_s": (0, "Longest running time as a subagent. 0 uses limits.task_timeout_s."),
    "max_turns": (0, "Model turns per run. 0 uses limits.max_turns."),
    "context_tokens": (0, "Context budget for local models and OpenRouter. 0 uses the model's window."),
    "memory": ("full", "Memory access: none, read or full."),
    "can_delegate_to": (["*"], "Agents it may delegate to when it has the delegate tools. [] means none, \"*\" means all."),
}
TOOL_GROUPS = ("host", "web", "browser", "memory", "conversations", "skill", "skills", "delegate", "tasks", "schedule", "owner", "image", "self", "plan",
               "files", "workspace", "settings", "mcp")


def agent_problems(name: str, data: Any) -> list[str]:
    if not isinstance(data, dict):
        return ["the file must contain a map"]
    out = [f"unknown key '{k}'" for k in data if k not in AGENT_KEYS]
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", name):
        out.append("file names use lowercase letters, digits and hyphens")
    for key, (default, _) in AGENT_KEYS.items():
        value = data.get(key, default)
        if isinstance(value, bool) != isinstance(default, bool) or not isinstance(value, (int, float) if isinstance(default, int) else type(default)):
            out.append(f"{key} has the wrong type")
    if out:
        return out
    if len(data.get("description", "")) < 5 or len(data.get("instructions", "")) < 5:
        out.append("description and instructions are required")
    out += [f"unknown tool group '{g}'" for g in data.get("tools", []) if g not in TOOL_GROUPS]
    if data.get("category") and data["category"] not in CATEGORIES:
        out.append(f"unknown category '{data['category']}'")
    if data.get("memory", "full") not in ("none", "read", "full"):
        out.append("memory must be none, read or full")
    if problem := model_ref(data.get("model", "")):
        out.append(problem)
    return out


PROMPT_FILES = ("agent/system-prompt.md", "agent/identity.md", "agent/personality.md", "agent/behavior.md", "agent/instructions.md", "tasks/standing-instructions.md")
PLACEHOLDERS = {"name", "identity", "personality", "behavior", "instructions", "environment", "agent", "agent_instructions", "agents", "skills"}


def prompt_problems(file: str, text: str) -> list[str]:
    if file != "agent/system-prompt.md":
        return []
    used = set(re.findall(r"\{\{(\w+)\}\}", text))
    out = [f"unknown placeholder {{{{{p}}}}}" for p in sorted(used - PLACEHOLDERS)]
    return out + [f"{{{{{p}}}}} is missing" for p in ("agent_instructions", "behavior") if p not in used]
