# Discord

Discord is where you work with the agent. It is an adapter: tasks, conversations and projects live in Castellan's own database and go on while Discord is unreachable.

## 1. Create the bot

1. Open https://discord.com/developers/applications and choose **New Application**.
2. Under **Bot**, choose **Reset Token** and copy the token. Under **Privileged Gateway Intents**, turn on **Message Content Intent**. The other two are not needed.
3. Under **Installation**, set the install link to **None** and under **Bot** turn off **Public Bot**, so nobody else can add it.
4. In Discord: Settings > Advanced > **Developer Mode**. Right-click your name and choose **Copy User ID**. Create a server for the agent, right-click it and choose **Copy Server ID**.

## 2. Configure

`./install.sh` asks for these. By hand:

```bash
castellan set-secret DISCORD_TOKEN
```

```bash
castellan set-owner 123456789012345678
```

```bash
castellan config set discord.guild_id 234567890123456789
```

## 3. Invite it

```bash
castellan discord-invite
```

This prints a link for your server with exactly these permissions: view channels, send messages (also in threads), read message history, embed links, attach files, add reactions, pin messages, create public and private threads, manage threads, manage channels. **Administrator is not needed.** `castellan doctor` checks the token, the owner, the server and each permission.

## 4. Set up the server

Run `/setup` in the server. It creates what is missing and leaves what exists alone, so you can run it again at any time:

GENERAL (general, quick-questions, announcements) · PROJECTS · OPERATIONS (system-status, task-activity, alerts, scheduled-jobs) · AGENTS (thinking, agent-activity, subagent-reports) · KNOWLEDGE (research, notes, ideas, decisions) · ARCHIVE

OPERATIONS and AGENTS are visible to you only, because they show your work. In five of their channels one message is kept up to date. Change the layout, names and live pages in `discord/workspace.yaml`.

## Who may do what

People are recognised by their Discord user ID, never by name. The rules are enforced in the program (`castellan/access.py`), before a model sees anything, and again for every tool call.

Only you, from any of your accounts. Everyone else is ignored: nothing is answered or stored, and an attempt by direct message is logged without its text.

**Several accounts.** Your main account (`castellan set-owner`) gets the messages. Add the others, for example the one on your tablet:

```bash
castellan accounts add 123456789012345678
```

`castellan accounts` lists them, `castellan accounts remove <id>` takes one away. You can also edit `access.accounts` in `security/access-control.yaml` or in the dashboard, or ask the agent, which then waits for your approval. **Each listed account can do everything, including commands on this machine.** In direct messages every account has its own chat; memory, tasks and records are the same.

An account added later may not see the channels that are hidden from others. Castellan tries to let it in and tells you if Discord does not allow that. The simplest way is a role with Administrator for that account.

**The server is yours alone.** With `discord.private_server` on (the default), the agent uses your private memory, notes and decisions in its channels. If it finds other accounts in the server, it tells you. Turn the setting off if other people should read along.

## Your server as a notebook

| Channel | What the agent puts there |
|---|---|
| #thinking | What it thinks while it works: one message per piece of work, with its own words between the steps and the tools it used |
| #notes | What is worth finding again, one thread per topic |
| #ideas, #research | Suggestions; results with sources |
| #decisions | Decisions and the reason |

It does this by itself. You can answer in any of these threads and it knows what the thread is about. #thinking shows what the agent says, not the model's hidden reasoning. `workspace.thinking_channel` renames it; empty turns it off. Missing channels are created when they are first needed. If you delete one, it stays deleted until `/setup`.

## Direct messages and the server

**Direct messages** are one private conversation with memory. After 30 minutes without a message (`conversations.compact_idle_minutes`) a chat is shortened: the next answer starts with a summary and the last messages, which uses less of your plan. Nothing is deleted. Quick questions are answered in place; work with several steps becomes a background task that reports back. When a topic grows, the agent offers to continue in the server, or you say "Move this to a channel".

**In the server**, mention the agent, reply to it, or write in a thread it opened. Which of these it reacts to is in `discord/discord.yaml`. A task gets its own thread with objective, one status message that is edited as work goes on, and the result. Slash commands are answered so that only you see the answer.

What other people write, and the content of websites, files and links, is passed to the model marked as data. Actions that change how the agent works are refused in a run that has read such content; ask again in a new message.

Plain language works for all of it:

> Create a channel for the RadioTrack project · Move this discussion into a thread · Summarize everything we've discussed in this channel · Find the conversation where we discussed PostgreSQL failover · Continue working on the task from yesterday · Archive this project · Give me a summary of everything you've worked on today · Stop sending progress updates unless something important happens · Use Ollama for this task · Why are you using OpenRouter?

## Commands

<!-- generated: commands -->
| Command | Options | What it does | Who |
|---|---|---|---|
| `/agent-status` | `agent` | Details about one agent | everyone, own things only |
| `/agents` |  | Agents that are running now | everyone, own things only |
| `/approvals` |  | Decisions that wait for you | owner |
| `/approve` | `id` `[decline]` | Approve or decline a waiting decision | owner |
| `/archive` |  | Archive this conversation; its record stays | everyone, own things only |
| `/bookmark` | `[note]` `[link]` | Bookmark something here, or list your bookmarks | everyone, own things only |
| `/config` | `[action]` | Check, reload or export the configuration | owner |
| `/conversation` | `[visibility]` `[progress]` `[project]` | This conversation's record, sharing and progress updates | everyone, own things only |
| `/conversations` | `[status]` | Recent conversations | everyone, own things only |
| `/decisions` | `[query]` | The decision log | everyone, own things only |
| `/delete-channel` | `channel` | Delete a channel or thread on Discord; its record stays | owner |
| `/digest` | `[hours]` | What happened recently | owner |
| `/export` | `[project]` `[format]` | Export this conversation or a project | everyone, own things only |
| `/heartbeat` | `[run_now]` | Show the last heartbeat or run one | owner |
| `/help` |  | What I can do | everyone, own things only |
| `/login` | `[provider]` | Sign in to Claude or ChatGPT again | owner |
| `/logs` | `[count]` `[errors_only]` | Recent log lines | owner |
| `/memory` | `[query]` | Search what I remember for you | everyone, own things only |
| `/model` | `[name]` `[scope]` `[hours]` | Show or switch the model | everyone, own things only |
| `/models` |  | Models you can use | everyone, own things only |
| `/new` |  | Start over here; records and long-term memory stay | everyone, own things only |
| `/new-channel` | `name` `[kind]` `[purpose]` `[shared]` | Create a channel, for a project with its own record | owner |
| `/new-thread` | `title` `[opening]` `[channel]` `[private]` | Continue this conversation in a new thread | everyone, own things only |
| `/notifications` | `[minimum]` `[quiet_hours]` `[progress]` `[digest]` | Show or change notifications | owner |
| `/project` | `name` `[refresh]` | A project's overview, ready to hand off | everyone, own things only |
| `/projects` |  | Projects you can see | everyone, own things only |
| `/provider-disable-api` |  | Turn Anthropic API billing off | owner |
| `/provider-enable-api` |  | Ask to enable Anthropic API billing; you confirm it separately | owner |
| `/provider-set` | `name` | Switch the global model | owner |
| `/providers` |  | Provider health and billing | owner |
| `/queue` |  | Work that is waiting or running, in order | everyone, own things only |
| `/recall` | `query` | Find earlier conversations and memories | everyone, own things only |
| `/restart` |  | Restart the agent; running tasks continue afterwards | owner |
| `/routing` |  | How models are chosen | owner |
| `/setup` |  | Create the standard categories and channels that are missing | owner |
| `/skills` |  | Installed skills | owner |
| `/status` |  | Health and load | everyone, own things only |
| `/summarize` | `[id]` | Summarize this conversation or another one | everyone, own things only |
| `/system` |  | Host and service diagnostics | owner |
| `/task` | `[objective]` `[id]` `[answer]` `[agent]` `[model]` | Start a background task, inspect one, or answer its question | everyone, own things only |
| `/task-cancel` | `id` | Cancel a task | everyone, own things only |
| `/task-list` |  | The task board: backlog, planned, in progress, blocked, completed, failed | everyone, own things only |
| `/task-pause` | `id` | Pause a task; its progress is kept | everyone, own things only |
| `/task-priority` | `id` `priority` | Change a task's priority | owner |
| `/task-resume` | `id` | Resume a paused, waiting, failed or cancelled task | everyone, own things only |
| `/tasks` | `[state]` | Recent tasks | everyone, own things only |
| `/tools` |  | Available tools | owner |
| `/usage` |  | Model usage and spending | owner |
<!-- end -->

Names from other tools you may look for: `/provider` and `/provider-status` are `/providers`; `/model-set` is `/model name`; `/queue-status` and `/paused-tasks` are `/queue`; `/resume-task` and `/pause-task` are `/task-resume` and `/task-pause`.

## How conversations are kept

Every direct message, channel and thread has a record in the database and a folder in `~/.local/share/castellan/conversations/<id>/`:

- `conversation.md`: title, IDs, type, objective, summary, decisions, open questions, tasks, files, related conversations. It is brought up to date after enough new messages, when the conversation goes quiet, on decisions and finished tasks, before archiving and at shutdown.
- `events.jsonl`: everything that happened. It is only ever added to.

Projects have the same in `projects/<name>/`. Before each answer the agent looks for related earlier conversations by meaning and words, only among those the person may see. Threads of finished tasks are archived after two days (`conversations.archive_task_threads_hours`). Quiet conversations and projects are suggested for archiving, never archived by themselves. **Deleting a channel in Discord deletes nothing here.** When the agent deletes one, it saves the record first and asks for your approval.

`/export` writes a conversation or project as Markdown or JSON.

## Notifications and the daily digest

`discord/notifications.yaml`, or `/notifications`:

```yaml
notifications:
  routes:                     # dm, thread (where the work was asked for) or #channel
    task_completed: [thread]
    task_failed: [thread, dm]
    approval: [dm]
  min_severity: normal        # low, normal, high, critical
  quiet_hours: "22:00-07:00"  # held until the morning; critical ones still arrive
  progress: normal            # off, important, normal, detailed
digest:
  enabled: true
  time: "08:00"
```

Messages that cannot be delivered wait in the database and are sent after a reconnect or restart.

## When a sign-in expires

The bot sends you a direct message with a **Sign in** button. Or use `/login`, with `provider: chatgpt` for ChatGPT. Open the link, sign in, and paste Claude's code into the form (**Enter code**); for ChatGPT, enter the code the bot shows on OpenAI's page. Waiting work then continues. Details: [PROVIDER_INTEGRATION.md](PROVIDER_INTEGRATION.md#signing-in-again).

## When Claude's limit is reached

The agent says so, saves the plan, finished steps and results, and puts the task in the queue. It continues at the reported reset time, or checks every 30 minutes when none was reported, and says that it resumed. Steps that were completed are not repeated, and a message that already went out is not sent again. `/queue` shows what waits. Which kinds of work may move to another provider instead is set in `routing.fallback_categories`.
