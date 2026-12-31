# Configuration

The files are in `~/.config/castellan` (`castellan config status` shows the folder). They are created at the first start and never overwritten by updates. New settings of a later version simply use their default until you set them.

```
agent/     identity.md personality.md behavior.md instructions.md system-prompt.md preferences.yaml
agents/    one file per agent: general.yaml researcher.yaml developer.yaml ...
security/  access-control.yaml policies.yaml
providers/ providers.yaml routing.yaml
discord/   discord.yaml workspace.yaml notifications.yaml
tools/     tools.yaml mcp.yaml servers.yaml
memory/    memory.yaml
tasks/     tasks.yaml scheduling.yaml standing-instructions.md
system/    system.yaml
```

## Changing something

Edit a file, use **Settings** in the dashboard, run `castellan config set <setting> <value>`, or ask the agent ("Remember to answer in German" goes to memory; "Set quiet hours to 22:00-07:00" changes the file).

- A change is **checked before it is used**. With a mistake, the last working version stays in use and you get the reason. A file is never applied in part.
- It takes effect within seconds. Settings marked "needs a restart" say so.
- Every version is kept (`retention.config_versions`). Compare and restore them in the dashboard or with `castellan config versions <file>` and `castellan config restore <file> <version>`.
- `castellan config export` and `import` move the configuration between machines.
- **Credentials do not belong here.** A file with something that looks like a key is refused. Use `castellan set-secret` or the dashboard; they are kept in `secrets/castellan.env` in the data folder, readable only by you, and never in backups.

## Which value wins

1. Rules in the program: who is the owner, API billing only after your confirmation. No file, prompt or message changes these.
2. Settings you list in `overrides.locked`: nothing below may differ.
3. The most specific choice: this task > the agent's file > the main task > this conversation > the project.
4. Your files.
5. The built-in default.

The model, planning, checking, progress level and a few other settings can be overridden per project, conversation or task. Ask "Why are you using this model?" or see **Models > Exceptions**: the answer names the level and the file. Choosing a model for one task never changes the global default, and a choice can end by itself ("use Ollama here for two hours").

## Personality and instructions

`agent/personality.md` is how the agent sounds, `behavior.md` how it works, `instructions.md` what it should always know about you. They are plain Markdown, and system-prompt.md puts them together. They cannot grant permissions.

## Adding an agent

Create `agents/<name>.yaml`. It is found, checked and offered to the other agents without a restart:

```yaml
description: Reviews Terraform changes for mistakes and cost
category: infrastructure
model: claude/sonnet          # leave out to follow the routing policies
tools: [host, web, memory, plan]
deny_tools: [write_file, edit_file]
max_runtime_s: 1200
instructions: |
  Read the plan output before the code. Report risks first, each with the file and line.
```

<!-- generated: agent-keys -->
| Key | Default | Meaning |
|---|---|---|
| `description` | `""` | What the agent is for. Other agents read this when they delegate. |
| `enabled` | `true` | false hides the agent. |
| `category` | `""` | Kind of work, used for routing: conversation, reasoning, coding, infrastructure, research, image_generation, image_analysis, embeddings, classification, background. Empty decides from the objective. |
| `model` | `""` | Preferred <provider>/<model>. Empty follows the routing policies. |
| `tools` | `[]` | Tool groups the agent may use. |
| `deny_tools` | `[]` | Single tools to leave out, by name. |
| `instructions` | `""` | The agent's own instructions, in Markdown. |
| `max_runtime_s` | `0` | Longest running time as a subagent. 0 uses limits.task_timeout_s. |
| `max_turns` | `0` | Model turns per run. 0 uses limits.max_turns. |
| `context_tokens` | `0` | Context budget for local models and OpenRouter. 0 uses the model's window. |
| `memory` | `"full"` | Memory access: none, read or full. |
| `can_delegate_to` | `["*"]` | Agents it may delegate to when it has the delegate tools. [] means none, "*" means all. |

Tool groups: `host`, `web`, `browser`, `memory`, `conversations`, `skill`, `skills`, `delegate`, `tasks`, `schedule`, `owner`, `image`, `self`, `plan`, `files`, `workspace`, `settings`, `mcp`.
<!-- end -->


## All settings

<!-- generated: settings -->
### agent/preferences.yaml

| Setting | Default | Meaning |
|---|---|---|
| `agent.name` | `"Castellan"` | The agent's name. |
| `agent.workspace` | `""` | Folder the agent works in. Empty means the workspace folder inside the data folder. |

### security/access-control.yaml

| Setting | Default | Meaning |
|---|---|---|
| `access.owner_id` | `0` | The Discord user ID of your main account. Messages from the agent go there. |
| `access.telegram_id` | `0` | The user ID of your Telegram account, the only one that is answered there. Set it with castellan telegram-pair. |
| `access.accounts` | `[]` | IDs of your other Discord accounts. Each has the same full access as the main one, including this machine, so list only accounts that are yours. |

### security/policies.yaml

| Setting | Default | Meaning |
|---|---|---|
| `approvals.required` | `["delete_channel", "archive_project", "self_update", "metered_provider"]` | Actions that wait for your approval. Enabling Anthropic API billing always asks and cannot be removed. |
| `approvals.expire_hours` | `72` | Unanswered approval requests are closed after this time. |
| `overrides.locked` | `[]` | Settings that projects, conversations and tasks may not override, for example routing.default. |
| `self_update.enabled` | `true` | Let the agent propose changes to its own code. |

### providers/providers.yaml

| Setting | Default | Meaning |
|---|---|---|
| `claude.enabled` | `true` | Use Claude through the Claude Code CLI, signed in with your own plan. |
| `claude.command` | `"claude"` | The Claude Code command or its full path. |
| `claude.models` | `["default", "opus", "sonnet", "haiku"]` | Models offered. Aliases follow the newest version; full model names work too. |
| `claude.effort` | `""` | Reasoning effort. Empty keeps the default. One of: (empty), low, medium, high, xhigh, max. |
| `claude.native_web` | `true` | Use Claude Code's own web search and page reader. |
| `claude.allow_usage_credits` | `false` | Continue on pay-as-you-go usage credits when the plan's limit is reached. Off means wait for the reset. |
| `claude.stop_at_utilization` | `0.97` | Stop at this share of the limit when usage credits are on in your account. |
| `chatgpt.enabled` | `true` | Use OpenAI models through the Codex CLI, signed in with your own ChatGPT plan. |
| `chatgpt.command` | `"codex"` | The Codex command or its full path. |
| `chatgpt.effort` | `""` | Reasoning effort. Empty follows claude.effort, or the model's default. One of: (empty), low, medium, high, xhigh, max. |
| `chatgpt.native_web` | `true` | Use OpenAI's own web search. |
| `chatgpt.allow_credits` | `false` | Continue on credits you bought when the plan's included use is spent. Off means wait for the reset. |
| `chatgpt.stop_at_utilization` | `0.97` | Stop at this share of the limit when your ChatGPT account has credits. |
| `anthropic.models` | `["default", "opus", "sonnet", "haiku"]` | Models offered with API billing. This provider stays off until you confirm it with /provider-enable-api. |
| `anthropic.daily_limit_usd` | `2.0` | API spending per day at most. |
| `anthropic.monthly_limit_usd` | `20.0` | API spending per month at most. |
| `anthropic.run_limit_usd` | `1.0` | API spending per agent run at most. |
| `ollama.enabled` | `true` | Use local models through Ollama. |
| `ollama.url` | `"http://127.0.0.1:11434"` | Address of the Ollama server. |
| `ollama.num_ctx` | `16384` | Context size requested from local models. |
| `ollama.embedding_model` | `""` | Embedding model. Empty picks one that is installed. |
| `ollama.preferred` | `{}` | Preferred local model per kind of work, for example coding: qwen3:8b. |
| `openrouter.enabled` | `false` | Use OpenRouter. |
| `openrouter.url` | `"https://openrouter.ai/api/v1"` | OpenRouter API address. |
| `openrouter.daily_limit_usd` | `1.0` | OpenRouter spending per day at most. |
| `openrouter.monthly_limit_usd` | `10.0` | OpenRouter spending per month at most. |
| `openrouter.allowed_models` | `[]` | Paid models that may be used, as patterns such as google/*. Free models are always allowed. |
| `openrouter.blocked_models` | `["anthropic/*"]` | Models that are never used. |
| `openrouter.preferred` | `{}` | Preferred OpenRouter model per kind of work. |
| `openrouter.image_estimate_usd` | `0.1` | Assumed cost of an image before the real one is known. |
| `openrouter.max_output_tokens` | `4096` | Longest answer per call. |

### providers/routing.yaml

| Setting | Default | Meaning |
|---|---|---|
| `routing.default` | `"auto"` | Global model choice. auto follows the policies; otherwise <provider>/<model>. |
| `routing.policies` | see `castellan config get routing.policies` | Models per kind of work, in order of preference. |
| `routing.fallback` | `true` | Try the next model when one breaks or cannot do the work. |
| `routing.fallback_categories` | `["conversation", "classification", "background", "embeddings", "image_analysis"]` | Kinds of background work that may move to another provider when a usage limit is reached. Other tasks are saved and wait for the reset. |
| `routing.learned` | `false` | Reorder models by how often they succeeded, once there is enough history. |
| `routing.learned_min_samples` | `8` | Runs needed per model before learning applies. |

### discord/discord.yaml

| Setting | Default | Meaning |
|---|---|---|
| `discord.enabled` | `true` | Connect to Discord. |
| `discord.guild_id` | `0` | ID of the agent's own server. Every other server is ignored. |
| `discord.private_server` | `true` | Only you read this server, so the agent uses your private memory, notes and decisions there. Turn it off if other people can read the channels. |
| `discord.channel_ids` | `[]` | Limit the agent to these channels and their threads. Empty means the whole server. |
| `discord.open_channel_ids` | `[]` | Channels where every message is for the agent, without a mention. |
| `discord.respond_to_mentions` | `true` | Answer when mentioned. |
| `discord.respond_to_replies` | `true` | Answer replies to the agent's messages. |
| `discord.respond_in_threads` | `true` | Answer every message in threads the agent opened. |
| `discord.prefix` | `""` | Also answer messages that start with this text, for example !c. Empty turns it off. |
| `discord.task_threads` | `true` | Give each background task started in a server channel its own thread. |
| `discord.stream_interval_s` | `1.5` | Seconds between edits while an answer is being written. |
| `discord.max_attachment_mb` | `25` | Largest attachment that is read. |
| `discord.presence` | `true` | Show what the agent is doing in its Discord status. |

### telegram/telegram.yaml

| Setting | Default | Meaning |
|---|---|---|
| `telegram.enabled` | `true` | Connect to Telegram once a bot token is stored. |
| `telegram.stream_interval_s` | `1.5` | Seconds between updates while an answer is being written. |

### discord/workspace.yaml

| Setting | Default | Meaning |
|---|---|---|
| `workspace.layout` | see `castellan config get workspace.layout` | Categories and channels created by /setup. access: owner hides a channel from everyone but your accounts. Existing channels are never duplicated. |
| `workspace.live_pages` | see `castellan config get workspace.live_pages` | Channels in which one message is kept up to date: status, board, jobs, agents or reports. Without discord.private_server, only in channels hidden from others. |
| `workspace.thinking_channel` | `"thinking"` | Channel in which you can follow what the agent is thinking while it works. Empty turns it off. |
| `workspace.projects_category` | `"PROJECTS"` | Category for project channels. |
| `workspace.archive_category` | `"ARCHIVE"` | Category for archived project channels. |
| `workspace.naming` | see `castellan config get workspace.naming` | Names of new channels and threads. |

### discord/notifications.yaml

| Setting | Default | Meaning |
|---|---|---|
| `notifications.routes` | see `castellan config get notifications.routes` | Where each event goes: dm, thread (where the work was requested) or #channel-name. |
| `notifications.direct_messages` | `["discord"]` | Chat platforms on which you get direct messages. One that is not set up is replaced by one that is. |
| `notifications.min_severity` | `"normal"` | Leave out anything less important. One of: low, normal, high, critical. |
| `notifications.quiet_hours` | `""` | Hold notifications during these hours, for example 22:00-07:00. Critical ones still arrive. |
| `notifications.progress` | `"normal"` | Progress in task threads: off, important (only problems and questions), normal, or detailed. One of: off, important, normal, detailed. |
| `notifications.progress_interval_s` | `20` | Seconds between edits of a task's status message. |
| `digest.enabled` | `false` | Send a daily digest. |
| `digest.time` | `"08:00"` | When the digest is sent. |

### tools/tools.yaml

| Setting | Default | Meaning |
|---|---|---|
| `tools.disabled` | `[]` | Tools no agent may use, by name. |
| `tools.max_output_chars` | `30000` | Longest tool output an agent sees; the rest goes to a file. |
| `tools.shell_timeout_s` | `600` | Default time limit of a shell command. |
| `browser.enabled` | `true` | Offer the browser tool. |
| `browser.headless` | `true` | Hide the browser window. |
| `browser.timeout_ms` | `30000` | Time limit of one browser step. |

### tools/mcp.yaml

| Setting | Default | Meaning |
|---|---|---|
| `mcp.servers` | `{}` | Outside MCP servers whose tools agents may use, by name. docs/MCP.md explains the entries. |
| `mcp.start_timeout_s` | `60` | Time a server gets to start and list its tools. |
| `mcp.refresh_minutes` | `15` | How often the list of tools is read again, for servers that do not announce changes. 0 never. |

### tools/servers.yaml

| Setting | Default | Meaning |
|---|---|---|
| `servers.hosts` | `{}` | Other servers that agents may use over SSH, by name. docs/SERVERS.md explains the entries. |
| `servers.wait_minutes` | `15` | How long an agent waits for your approval of a command before it goes on without it. |

### memory/memory.yaml

| Setting | Default | Meaning |
|---|---|---|
| `memory.enabled` | `true` | Use long-term memory. |
| `memory.retrieve_limit` | `8` | Memories added to a prompt at most. |
| `memory.min_score` | `0.18` | Leave out weaker matches. |
| `memory.weights` | `{"semantic": 0.5, "keyword": 0.25, "recency": 0.1, "importance": 0.15}` | What counts when memories are ranked. |
| `memory.half_life_days` | `45` | After this time a memory's recency counts half. |
| `memory.duplicate_similarity` | `0.92` | Memories more alike than this are merged. |
| `memory.archive_after_days` | `120` | Archive unimportant memories that were never used. |
| `memory.workflow_repeat_threshold` | `3` | Similar tasks needed before the agent writes a skill. |
| `learning.enabled` | `true` | After a larger task, let a model look whether it is worth a new skill or a better one. |
| `learning.min_tool_calls` | `8` | A task counts as larger from this many tool calls. One that a check sent back counts as well. |
| `learning.reviews_per_day` | `3` | Reviews in 24 hours at most. Each is one or two short model calls. |
| `learning.approval` | `"outside"` | Which skills written by the agent wait for your approval: outside = those from work with content from outside, always = all, never = none. One of: outside, always, never. |
| `conversations.summarize_after_messages` | `8` | Update a conversation's record after this many new messages. |
| `conversations.summarize_idle_minutes` | `15` | Also update it once the conversation has been quiet this long. |
| `conversations.compact_idle_minutes` | `30` | After this long without a message a chat is shortened: the next answer gets the summary and the last messages, not everything. 0 turns it off. |
| `conversations.compact_keep_messages` | `6` | Messages kept word for word when a chat is shortened. |
| `conversations.recall_limit` | `3` | Related earlier conversations added to a prompt at most. |
| `conversations.archive_task_threads_hours` | `48` | Archive the thread of a finished task after this time. 0 turns it off. |
| `conversations.inactive_days` | `30` | Suggest archiving conversations and projects that are quiet this long. 0 turns it off. |
| `conversations.history_chars` | `24000` | How much of a conversation a model without its own session sees. |

### tasks/tasks.yaml

| Setting | Default | Meaning |
|---|---|---|
| `orchestration.plan` | `true` | Plan a task before starting. |
| `orchestration.verify` | `true` | Have results checked by a second agent. Costs about one extra run per task. |
| `limits.max_concurrent_tasks` | `2` | Tasks at the same time. |
| `limits.max_concurrent_chats` | `2` | Conversations answered at the same time. |
| `limits.max_concurrent_agents` | `3` | Agents at the same time, subagents included. |
| `limits.max_delegation_depth` | `2` | Levels of delegation. |
| `limits.max_subagents_per_task` | `12` | Subagents per task. |
| `limits.task_timeout_s` | `14400` | Longest working time per task. |
| `limits.chat_timeout_s` | `1800` | Longest working time per answer. |
| `limits.max_turns` | `80` | Model turns per agent run (local models and OpenRouter). |
| `limits.max_attempts` | `3` | Attempts after an error. |
| `limits.max_revisions` | `2` | Corrections after a failed check. |
| `limits.min_free_memory_mb` | `300` | Hold new tasks while less memory than this is free. |
| `limits.retry_backoff_s` | `30` | First pause before another attempt. It grows with each one. |
| `queue.max_claude_tasks` | `2` | Tasks that use Claude at the same time. |
| `queue.retry_unknown_reset_s` | `1800` | How often to check a provider that did not say when its limit resets. |
| `queue.expire_waiting_days` | `14` | Fail tasks that waited longer than this for a provider. 0 keeps them forever. |
| `queue.stale_task_days` | `7` | Remind about tasks that are paused or wait for an answer this long. 0 turns it off. |
| `queue.dm_summary` | `true` | Send one direct message when a limit pauses work and when it resumes. |

### tasks/scheduling.yaml

| Setting | Default | Meaning |
|---|---|---|
| `scheduler.timezone` | `""` | Time zone for schedules, quiet hours and the digest. Empty uses the host's. |
| `scheduler.tick_s` | `5` | Seconds between looks at the schedule. |
| `scheduler.missed_grace_s` | `3600` | Recurring jobs missed by more than this are skipped. |
| `heartbeat.enabled` | `true` | Check the host and providers regularly, without a model. |
| `heartbeat.interval_s` | `300` | Seconds between checks. |
| `heartbeat.wake_interval_s` | `14400` | Seconds between wake-ups for standing instructions. |
| `heartbeat.max_wakes_per_day` | `6` | Wake-ups per day at most. |
| `heartbeat.consolidate_hour` | `4` | Hour of the nightly maintenance. |
| `heartbeat.disk_alert_percent` | `90` | Warn when the disk is this full. |
| `heartbeat.memory_alert_percent` | `95` | Warn when memory is this full. |
| `heartbeat.backup_keep` | `7` | Nightly backups to keep. |

### system/system.yaml

| Setting | Default | Meaning |
|---|---|---|
| `dashboard.host` | `"127.0.0.1"` | Address the dashboard listens on. 127.0.0.1 is this machine only; 0.0.0.0 is the whole network. Not used in a container, where the image decides. Needs a restart. |
| `dashboard.port` | `8787` | Port of the dashboard. Needs a restart. |
| `dashboard.session_hours` | `72` | How long a dashboard sign-in lasts. Needs a restart. |
| `dashboard.allowed_hosts` | `[]` | Extra host names under which the dashboard is reached. |
| `retention.events_days` | `30` | Keep task history this long. |
| `retention.tool_calls_days` | `60` | Keep the log of commands and tools this long. |
| `retention.artifacts_days` | `90` | Keep generated and uploaded files this long. Files saved to a project stay. |
| `retention.logs_mb` | `20` | Size of one log file; five older ones are kept. Needs a restart. |
| `retention.config_versions` | `50` | Earlier versions kept per configuration file. |

<!-- end -->
