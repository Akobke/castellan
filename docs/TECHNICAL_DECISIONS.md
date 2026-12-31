# Technical decisions

| Decision | Why | Cost |
|---|---|---|
| One process, SQLite | A home server or small VPS needs no broker. Fewer parts can break. | One machine only |
| Official Claude Code CLI, not the API | The only supported way to use a Claude plan. No key, no surprise bill. | Starting a run takes a second or two |
| Official Codex CLI for ChatGPT, not the API | It uses the plan you have. An API key would be billed separately. | A second program to keep up to date |
| Signing in through the bot starts the provider's program | Passwords and logins stay between you and the provider | Claude's one-time code passes through Discord |
| Castellan's own tools for every model | One place for permissions, logs, limits and injection rules | The CLIs' built-in tools are unused |
| Outside MCP servers are connected by Castellan, not by the CLIs | One record, one set of limits, and they work with every model | The CLIs' own MCP settings are unused |
| A new MCP server offers no tools until you list them | You decide what a stranger's program may do here | One more step |
| Only the owner is served, from any of their accounts | One person uses it. Fewer rules, and nothing to get wrong | Sharing it with others means a second installation |
| Quiet chats continue from a summary | A long session is sent again with every message and uses up the plan | Details that are not in the summary have to be looked up |
| Tasks wait at a usage limit by default | Half a task by a weaker model is worse than a later whole one | Configurable per kind of work |
| A second agent checks results | It finds unfinished work that the first one calls done | About one extra run per task; can be turned off |
| Configuration in files, state in the database | Files can be edited, compared and copied. State needs transactions. | Two places |
| Same folders on Linux and macOS | One set of instructions | Not the usual place on macOS |
| The server counts as private while `discord.private_server` is on | It is the agent's notebook, and only you read it | You have to keep others out; Castellan tells you when it sees other accounts |
| A run that has read outside content cannot change settings | Text on a website must not reconfigure the agent | You sometimes repeat a request |
| No command blocklist for the owner | You asked for full administration. Blocklists are easy to get around and give false safety. | The log is the control: every command, its output and its cause are kept |
| Protected settings by request, not by the agent | Plain words are enough, but the decision is a button only the owner can press | One more step |
| Built dashboard is committed | Servers need no Node | Build before committing |
| Claude Code and Codex are not in the container image | Anthropic's conditions for shipping Claude Code; smaller image, and you control their updates | One command after the first start |
| In a container the image sets the dashboard's address, not the configuration | A configuration moved elsewhere must not open its dashboard to the network | `dashboard.host` has no effect there |
| A backup before every database upgrade | Older versions cannot read a newer database | The first start after some updates takes longer |
| Several chat platforms at once; notes, `#channel` routes and thinking stay on the one with a server | Each conversation has one place, and nothing is written twice | Without Discord there are no notes channels |
| Texts are written with Discord's formatting everywhere | One internal format; another platform converts it | Its converter has to know that format |
| Other servers are reached with the `ssh` program, without the user's own SSH settings | Proven, and nothing on this machine changes what happens | OpenSSH has to be installed |
| No SSH passwords | A key per server can be taken back alone, and nothing has to be typed or kept in readable form | One command on each server at the start |
| "Ask first" is described as a rule, not as a wall | The agent has the shell of the machine that holds the keys | A firm limit needs a limited account on the other server |
| The look back after a task is one model call without tools, on a redacted record | Cheap, and a record with hostile text in it can propose a skill at most | It writes instructions only, no scripts |
| Skills from work with outside content wait for approval, unrun | A web page must not write lasting instructions | It relies on the record of what was read: a page fetched with `curl` in the shell is not recognised |
| Telegram by long polling | No open port and no public address | One program per bot; Telegram keeps messages for 24 hours |
| Pairing with a code instead of typing an ID | The ID comes from Telegram itself, so no typing error locks you out or lets someone in | Needs the terminal once |
| Answers in Telegram are written as drafts | Nothing half-finished stays after a crash, and the notification comes with the answer | A draft disappears after 30 seconds if it is not renewed |
| Name | Anthropic's terms do not allow Claude in product names. A castellan keeps a castle. | |

**What the protection cannot do.** You can give your agent a shell, and a shell can change files, also Castellan's own. Marking outside content as data and refusing sensitive actions after reading it lowers the risk of prompt injection; it does not remove it. Do not store on this machine what the agent must never reach.
