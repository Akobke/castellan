# Castellan

A self-hosted agent that keeps your server: it answers on Discord and Telegram, runs long tasks in the background, administers its host, browses, remembers, and works on projects over weeks. It uses your Claude plan through the official Claude Code CLI first, then your ChatGPT plan through OpenAI's Codex CLI if you have one, local models through Ollama and, if you turn it on, OpenRouter.

**Private by default.** The dashboard listens on 127.0.0.1, direct messages are for you alone, and no Anthropic API key is needed or used.

## Install

Linux (Debian and Ubuntu first; others with systemd should work) or macOS. You need Git, a Claude plan (Pro or higher) or Ollama, and `sudo` for the service on Linux.

```bash
curl -fsSL https://raw.githubusercontent.com/Akobke/castellan/main/get.sh | bash
```

This downloads the program to `~/castellan` (`CASTELLAN_DIR` changes that) and runs `install.sh` there. Running it again updates it, or finishes an installation that was interrupted. To read everything first, clone the repository and run `./install.sh` yourself.

The installer gets a private Python when the system's is too old, sets up the browser, offers to install and sign in to Claude Code and Codex, asks for a dashboard password, Discord and Telegram, installs the service (systemd or launchd) and checks everything. Run it as the user the agent should be. For root tasks the agent uses `sudo`, so give that user passwordless `sudo` only if it should administer the whole machine.

**In a container instead:** `docker compose up -d` in a copy of this repository, then [docs/DOCKER.md](docs/DOCKER.md). A container looks after itself only. For an agent that administers the whole server, use the installation above.

| Command | What it does |
|---|---|
| `./install.sh --check` | Says what is present and missing. Changes nothing. |
| `./update.sh` | Shows what is new, makes a backup and reads it back, updates, restarts, checks. Goes back by itself if anything fails, and keeps messages that arrived meanwhile. |
| `./update.sh --rollback` | Undoes the last update. Messages and memories stay. Settings stay too, unless the old version could not read them; then it says so and keeps the newer files in a folder next to them. |
| `castellan verify` | Checks the database, the running service, Discord, Telegram and a test chat with a stand-in model. Costs and posts nothing. |
| `./uninstall.sh` | Removes service and program. **Keeps your configuration and data.** `--purge` deletes them after you type a confirmation. |
| `castellan doctor` | Checks every dependency and says how to fix problems. |
| `castellan backup`, `castellan restore <file>` | Full backup without credentials, and back. One is made every night. |

## Use

- **Discord:** follow [docs/DISCORD.md](docs/DISCORD.md). Send the bot a direct message, or mention it in its server. `/help` lists the commands. If a sign-in expires, `/login` renews it from your phone.
- **Telegram**, in addition or instead: follow [docs/TELEGRAM.md](docs/TELEGRAM.md). One private chat, with files, approvals and notifications.
- **Dashboard:** http://127.0.0.1:8787. From another computer: `ssh -L 8787:127.0.0.1:8787 you@server`.
- **Command line:** `castellan task "Check why the backups grew"`, `castellan tasks`.

## Manage it in plain words

"Don't disturb me between ten and seven", "make a reviewer agent for Terraform", "why did you use this model?", "is everything all right?" The built-in `castellan` skill knows how everything works and where it is set, in Discord and in the dashboard's chat. Changes are checked first and every version is kept. Security and billing settings become a request that you approve with a button. Passwords and keys never go through a conversation; the skill tells you the command.

## Make it yours

Everything is in text files outside the program folder, `~/.config/castellan`: personality, instructions, agents, providers, Discord behaviour, notifications. Edit them there, in the dashboard, or ask the agent. Changes are checked first and used within seconds; an invalid file never replaces a working one. See [docs/CONFIGURATION.md](docs/CONFIGURATION.md).

## Where things are

| | Default | |
|---|---|---|
| Program | this folder | replaced by updates |
| Configuration | `~/.config/castellan` | yours; no credentials |
| Data | `~/.local/share/castellan` | database, conversations, projects, files, backups, `secrets/` |
| Logs | `~/.local/state/castellan/logs` | |

To move them, copy [.env.example](.env.example) to `.env`.

## Documents

- [Discord](docs/DISCORD.md) · [Telegram](docs/TELEGRAM.md) · [Configuration](docs/CONFIGURATION.md) · [Providers and billing](docs/PROVIDER_INTEGRATION.md) · [Outside MCP servers](docs/MCP.md) · [Other servers over SSH](docs/SERVERS.md) · [Docker](docs/DOCKER.md)
- [Architecture](docs/ARCHITECTURE.md) · [Technical decisions](docs/TECHNICAL_DECISIONS.md) · [Implementation plan](docs/IMPLEMENTATION_PLAN.md)
- [Changes](CHANGELOG.md) · [Project status](PROJECT_STATUS.md), including what is not verified · [Next steps](NEXT_STEPS.md)

## Develop

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]" && .venv/bin/python -m pytest -n 4
```

The tests use simulated providers and a simulated Discord. They need no account and cost nothing. The dashboard is in `dashboard/` (`npm install`, `npm run build`); its build output is committed, so servers need no Node. After changing settings or commands, run `python scripts/make_docs.py`.

## License

[GNU Affero General Public License, version 3](LICENSE) (AGPL-3.0-only). You may use, change and share Castellan. If you distribute a changed version, or let others use one over a network, you must offer them its source under the same license.
