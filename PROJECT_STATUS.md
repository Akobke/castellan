# Project status

30 December 2026. Version 0.1.0, private repository. All planned parts are built. What has been checked, and how, is listed here; what has not is listed below it.

## Checked

| Part | How |
|---|---|
| Task engine: planning, delegation, checking, retries, queue, dependencies, crash recovery | Automated tests |
| Usage limits: checkpoint, restart while waiting, resume without repeating finished steps, never API billing | Automated tests with simulated limits |
| Access: owner-only direct messages, members, other servers, private memories and conversations, member files, internal network addresses | Automated tests, also at the level of single tool calls |
| Discord: records, threads, channels, projects, status messages, live pages, approvals, commands, reconnect, outbox, `/setup` twice | Automated tests with a **simulated** Discord |
| Configuration: validation, hot reload, versions, last working version, precedence, agents from files, export and import | Automated tests |
| Claude Pro through the Claude Code CLI: chat with a shell tool, image understanding, delegation with independent check | Live run on macOS on 30 December 2026. All runs were counted to the subscription. |
| Dashboard | Every page looked at in a browser on desktop width, partly with example data, and measured for overflow at phone width; file editor tried with a wrong and a right change |
| Installer on macOS | Real run in a separate home folder, without the launchd service |
| Update, undoing a broken update, uninstall | Automated tests with a real Git repository in a temporary folder |

## Not checked

| Part | Why | What it takes |
|---|---|---|
| **Linux**: tests, installer, systemd service, restart after a crash | The GitHub Actions run that does this on Ubuntu 22.04 and 24.04 was still waiting for a machine | See the Actions page of the repository; fix what it reports before relying on a Linux server |
| The web browser tool with a real Chromium | Not installed on the development machine; the same GitHub run covers it | As above |
| A real Discord server | No bot token was available | [docs/DISCORD.md](docs/DISCORD.md), then `castellan doctor` |
| A real usage limit of the Claude plan | It cannot be triggered on purpose | It will show in the first busy week |
| OpenRouter and image generation with a real key | No key | Store a key and enable it |
| Anthropic API billing with a real key | No key, and it costs money | Only if you want it |
| Ollama answering in a full run | Its models were listed during the work, but the server was not running at the end | `castellan task "..." --model ollama/qwen3:8b` |
| The launchd service on macOS | It would have changed the owner's own machine | `./install.sh` |
| Weeks of continuous operation, reboots of a real server | Time | |

## Known limits

- Members of the server cannot use your Claude plan (Anthropic's terms) and cannot run code. They need Ollama or OpenRouter.
- An agent with a shell can also change Castellan's own files. Every command is logged; there is no blocklist, as requested.
- Marking outside content as data lowers the risk of prompt injection but does not remove it. The rule against changing settings after reading outside content holds for that run only.
- `web_search` for models other than Claude reads DuckDuckGo's result page and can break when that changes.
- Skills are written by the agent or by you, or installed from a source you name. Skills from outside stay switched off until you enable them.
- Scheduled and heartbeat tasks run in one pass, without the independent check.
- The macOS service runs while you are logged in.
- One machine, one owner. PostgreSQL is prepared for in the design, not built.
- The owner can read every conversation in the dashboard, also members' private ones. Tell your members.
