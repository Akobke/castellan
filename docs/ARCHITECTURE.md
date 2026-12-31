# Architecture

One Python process (asyncio) with a SQLite database. No broker and no second service to keep alive.

```
 Discord, Telegram   Dashboard (React)      Command line
    \                |                     /
     Access: who is this, what may they do            access.py
                     |
   Conversations / Projects / Approvals / Commands    conversations.py approvals.py commands.py
                     |
   Orchestrator: persistent task state machine        orchestrator.py
     plan -> work -> delegate -> check -> report
          |                    |
   Router (policies, health,   Tools (host, web, browser, memory, files,
   limits, budgets) routing.py workspace, schedule ...)  tools/
          |
   Providers: Claude Code CLI, Codex CLI, Ollama, OpenRouter, Anthropic API (off), local embeddings
```

| Module | Task |
|---|---|
| `app.py` | Wires everything, starts and stops it, applies configuration changes |
| `access.py` | Who is the owner (by account ID), and what may be read or used where |
| `config.py`, `schema.py`, `overrides.py` | Files, validation, versions, hot reload; every setting and default; which value wins and why |
| `orchestrator.py` | Queue, dependencies, checkpoints, limits, delegation, verification, recovery |
| `agents.py` | Prompts from the Markdown files, agent definitions |
| `routing.py`, `providers/` | Choice of model with an explanation; one adapter per provider with typed errors |
| `signin.py` | Signing in to a plan again through the provider's own program |
| `memory.py` | Long-term memory: scopes, hybrid search, merging, decay |
| `conversations.py` | Records, event history, summaries, search, decisions, bookmarks, projects |
| `surface.py`, `discord_workspace.py`, `discord_bot.py`, `discord_commands.py` | What a chat platform is and can do, the ones in use, and Discord |
| `thinking.py` | The #thinking channel: what agents say between steps, one message per piece of work |
| `notify.py` | Routes, severity, quiet hours, digest, outbox |
| `heartbeat.py`, `scheduler.py` | Checks without a model, standing instructions, cron and one-time jobs, upkeep |
| `verify.py` | Checks after an update, including a test message in a temporary home with a stand-in model |
| `mcp.py` | Lends Castellan's tools to the Claude and Codex programs |
| `servers.py` | Other servers over SSH: keys, identity, rights, and the tools `list_servers` and `server_shell` |
| `mcp_client.py` | The other direction: connects to outside MCP servers and puts their tools in the registry, one task per server |
| `tools/manage.py`, `skills_builtin/castellan/` | Looking at and changing Castellan in plain words |
| `telegram_bot.py`, `telegram_api.py`, `telegram_text.py`, `pairing.py` | Telegram: polling and the private chat, the calls to its API, formatting, and the one-time code |
| `learning.py` | After a larger task: is there a skill in it? Every skill a model writes is saved through it, after approval where that is needed |
| `container.py`, `Dockerfile`, `compose.yaml`, `docker/` | What differs in a container; the image, its check and its release |
| `selfdev.py`, `scripts/bootguard.py` | Self-updates in a worktree, tests, approval, rollback |
| `web/` | API and the built dashboard |

## A task's life

`pending -> planning -> running <-> delegated -> completed | failed | cancelled`, and `waiting` with a reason (question, approval, paused, usage limit, sign-in, network, retry). Each change is written to the database before it is acted on. The state holds the plan with finished steps, a session to continue, results of subagents and the reason for a wait, so a restart, a reboot or a usage limit continues the task from there.

Tools that must not happen twice (sending a message, starting a task) store the hash of their call per task. When a resumed run repeats one, it gets the earlier result. A shell command that was interrupted is not known to have finished, so the agent is told to check the state first.

A slot is a running model. A task that waits for its subagents gives its slot back, so deep delegation cannot lock up. Subagents report to their parent, never to a channel.

## Data

SQLite in WAL mode, with numbered migrations in `db.py`. All access goes through `Database`, which uses plain SQL with `?` parameters. Moving to PostgreSQL means replacing that class, the FTS5 search and a few date functions; ids are text and no logic depends on row order.

Backups are consistent copies made while running. They contain configuration, database, records and skills, and no credentials.

## Failure

| What | What happens |
|---|---|
| Usage limit | Checkpoint, wait until the reported reset or a regular check, continue in the same place |
| Provider down, network gone | Growing pauses; interactive messages may move to another provider, tasks only where configured |
| Sign-in expired | Waits, tells the owner what to run, checks again |
| Discord gone | Work goes on; messages wait in the outbox; missed messages are read after the reconnect. After a day the important ones go to your direct messages on another platform, if one is connected |
| No chat platform set up | Work goes on in the dashboard. Messages for a platform are marked as dropped after a minute instead of waiting; results stay in the task and conversation records, approvals in the dashboard |
| Channel deleted | Records stay; messages go to the owner directly |
| Crash or reboot | The service manager restarts; tasks go back into the queue; five times at most |
| Invalid configuration | The last working version stays |
| Bad update | `update.sh` runs `castellan verify` before and after the restart; a failed check or three failed starts undo code, database and configuration. The database is replaced only if the update changed its layout, damaged it or lost rows; newer rows are carried over and the replaced file stays |
