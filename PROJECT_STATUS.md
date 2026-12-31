# Project status

30 December 2026. Version 0.1.0. All planned parts are built. What has been checked, and how, is listed here; what has not is listed below it.

## Checked

| Part | How |
|---|---|
| Task engine: planning, delegation, checking, retries, queue, dependencies, crash recovery | Automated tests |
| Usage limits: checkpoint, restart while waiting, resume without repeating finished steps, never API billing | Automated tests with simulated limits |
| Access: only the owner's accounts, other servers, private memories, internal network addresses | Automated tests, also at the level of single tool calls |
| Notes, the #thinking channel, several accounts, shortening quiet chats | Automated tests with a **simulated** Discord |
| Discord: records, threads, channels, projects, status messages, live pages, approvals, commands, reconnect, outbox, `/setup` twice | Automated tests with a **simulated** Discord |
| Configuration: validation, hot reload, versions, last working version, precedence, agents from files, export and import | Automated tests |
| Claude Pro through the Claude Code CLI: chat with a shell tool, image understanding, delegation with independent check | Live run on macOS on 30 December 2026. All runs were counted to the subscription. |
| ChatGPT through the Codex CLI | The real Codex 0.180.0 against a **pretend** OpenAI server: tool use, resumed chat, web search, a blocked attempt to write files. Limits, credits and errors: automated tests with a stand-in |
| Several chat platforms at once | Automated tests with two **simulated** platforms: only one, only the other, both and none; an outage on one. approvals decided once and shown on both |
| Telegram: pairing, strangers and groups, restart, chat, drafts, files, commands, approvals, 409, 429, formatting | Automated tests with a **fake** Bot API, written from the documentation of version 10.5; a real run of the agent and `castellan telegram-pair` against the same kind of fake |
| Learning after tasks: when it looks, what it may change, approval, limits | Automated tests with scripted model answers. How good the decisions and texts of a real model are was **not** tried |
| Signing in from Discord and the dashboard | Both real programs were started, gave their link or code, and Claude's refused a wrong code. The rest: automated tests with stand-ins |
| Dashboard | Every page looked at in a browser on desktop width, partly with example data, and measured for overflow at phone width; file editor tried with a wrong and a right change |
| The `castellan` skill | Automated tests: its tools, refusals, approvals, and that every setting, tool and command it names exists. Its text was also tried with the real Claude Code on 30 December 2026 |
| Outside MCP servers: both transports, crash and reconnect, a server that hangs at the start, allowed and denied tools, marking as outside content, secrets, changes while running, changed tools | Automated tests with a stand-in program (the older protocol) and a local HTTP server made with the official package (the newest protocol) |
| Other servers over SSH: keys, identity and its change, the three rights, approval, time limits | Automated tests against a real `sshd` on the same machine; the setup command and each kind of rights by hand on a fresh Debian 13. A real model using it, and systems other than Debian, were **not** tried |
| Installer with the browser on a minimal Debian 13 | Real run as root in a container, without the service; then `castellan doctor` and the browser tests with the real Chromium |
| Installer on macOS | Real run in a separate home folder, without the launchd service |
| Linux: tests, installer as a normal user and as root, systemd service, restart after a crash, uninstall, web browser tool with a real Chromium | GitHub Actions on Ubuntu 22.04 and 24.04, Python 3.11 and 3.13, 30 December 2026 |
| Container image, with and without a browser | `docker/check.sh` with the real Compose file on arm64, and the plain one on amd64 by emulation: first start, password, sign-in, `castellan verify`, a chat with a stand-in for Ollama and without Claude Code, crash, restart on request, replaced container, database upgrade and going back. The real Claude Code and Codex were installed into the volume and were still there in a new container |
| Release of the image | The script that names and joins the images, against a local registry |
| Update, undoing a broken update, uninstall | Automated tests with a real Git repository in a temporary folder and a running agent; systemd is played by a script, Discord is not connected |
| Updating an installation from before MCP servers, containers and Telegram (`70e7890`), undoing that, and repeating it | By hand on Debian 13 (arm64) with a real systemd, installed as root, with hardly any data and without Discord or a sign-in |
| The test suite on a machine where Castellan is installed | Run as root and as a normal user with `sudo` in a container, with a dummy unit file and a `systemctl` that only writes down its calls: there were none. The suite of 30 December 2026 had stopped a live service this way |
| A second copy of Castellan does not update, remove or replace the service of the first | Automated tests; on macOS with a real launchd file, but without loading it |

## Not checked

| Part | Why | What it takes |
|---|---|---|
| A real Telegram bot | No bot token was available | The checklist in [NEXT_STEPS.md](NEXT_STEPS.md) |
| A real Discord server | No bot token was available | [docs/DISCORD.md](docs/DISCORD.md), then `castellan doctor` |
| An MCP server made by someone else, and a real model using its tools | It needs a program or account that you choose | [docs/MCP.md](docs/MCP.md), then `castellan mcp test <name>` and a question |
| ChatGPT with a real account, and a completed sign-in through the bot for either plan | Only the owner can sign in | `/login provider: chatgpt`, then `/model chatgpt` and a question |
| A real usage limit of the Claude plan | It cannot be triggered on purpose | It will show in the first busy week |
| OpenRouter and image generation with a real key | No key | Store a key and enable it |
| Anthropic API billing with a real key | No key, and it costs money | Only if you want it |
| Ollama answering in a full run | Its models were listed during the work, but the server was not running at the end | `castellan task "..." --model ollama/qwen3:8b` |
| The launchd service on macOS | It would have changed the owner's own machine | `./install.sh` |
| Signing in to Claude or ChatGPT inside a container | Only the owner can sign in. Claude's program showed its link there | The commands in [docs/DOCKER.md](docs/DOCKER.md) |
| The image check and release on GitHub | Nothing was pushed | A pull request, then a version tag |
| The browser image on amd64 | Checked on arm64 only | The same pull request |
| Weeks of continuous operation, reboots of a real server | Time | |

## Known limits

- It serves one person. Other people in the server get no answer, but they can read channels that are visible to them.
- #thinking shows what the agent says between steps. The model's hidden reasoning is not available.
- When a quiet chat is shortened, details that are in neither the summary nor the last messages must be looked up. Every message stays in the record.
- An agent with a shell can also change Castellan's own files. Every command is logged; there is no blocklist, as requested.
- Marking outside content as data lowers the risk of prompt injection but does not remove it. The rule against changing settings after reading outside content holds for that run only.
- Bought ChatGPT credits are protected by a check every two minutes, not by a hard stop at OpenAI.
- `web_search` for models other than Claude and ChatGPT reads DuckDuckGo's result page and can break when that changes.
- Skills are written by the agent or by you, or installed from a source you name. Skills from outside stay switched off until you enable them.
- Scheduled and heartbeat tasks run in one pass, without the independent check.
- Outside MCP servers: tools only, no sign-in through a browser. A program started as a server has the agent's rights.
- A container looks after itself only. It has no root rights inside and does not undo a bad update by itself.
- The macOS service runs while you are logged in.
- One machine, one owner. PostgreSQL is prepared for in the design, not built.
