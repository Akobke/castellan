# Outside MCP servers

An MCP server is a program or a web service that offers tools: a calendar, a ticket system, a database. Castellan connects to the servers you name and puts the tools you allow next to its own. Every model gets them in the same way, with the same record of each call and the same limits.

None is configured at first, and a new server offers **no tools until you list them**.

## Adding one

1. If it needs a credential, store it under a name that starts with `MCP_`. The command asks for the value:

   ```bash
   castellan set-secret MCP_TICKETS
   ```

2. Describe the server in `tools/mcp.yaml`, in the configuration folder or under **Settings > Files** in the dashboard:

   ```yaml
   mcp:
     servers:
       tickets:
         transport: http
         url: https://tickets.example.org/mcp
         headers:
           Authorization: {secret: MCP_TICKETS, prefix: "Bearer "}
         allow_tools: [search_tickets]
       notes:
         transport: stdio
         command: /opt/notes/bin/notes-mcp
         args: [--folder, /srv/notes]
         env:
           NOTES_TOKEN: {secret: MCP_NOTES}
           NOTES_MODE: fast
   ```

3. See whether it works and which tools it has:

   ```bash
   castellan mcp test notes
   ```

4. Put the names you want in `allow_tools`. `["*"]` allows all, also ones the server adds later.

Changes and new credentials apply within seconds, without a restart. You can also ask the agent to add a server. It can only file a request, which shows the exact command or address, and you approve it with a button.

## The entries

| Key | Default | Meaning |
|---|---|---|
| `transport` | | `stdio` starts a program on this machine, `http` connects to an address (Streamable HTTP). Required. |
| `enabled` | `true` | `false` disconnects the server and removes its tools. |
| `command`, `args` | | stdio: the program and its arguments. |
| `env` | `{}` | stdio: variables for the program. |
| `url` | | http: the address. With a credential it must be `https://`, except in your own network. |
| `headers` | `{}` | http: headers. |
| `timeout_s` | `120` | Time limit of one call. |
| `allow_tools` | `[]` | Tools agents may use, by the server's own names. Empty means none, `"*"` all. |
| `deny_tools` | `[]` | Tools to leave out, even if they are allowed. |
| `repeatable` | `[]` | Tools that only look something up, though the server does not say so. |

Names have up to 20 lowercase letters, digits and single hyphens. A tool appears to agents as `<server>__<tool>`, for example `tickets__search_tickets`. Long names, and names that would clash, get a short ending.

A value in `env` or `headers` is text, `{secret: MCP_NAME}`, or `{secret: MCP_NAME, prefix: "Bearer "}`. Something that looks like a credential is refused as plain text.

## What you should know about safety

- **A stdio server is a program with the agent's rights.** Castellan limits what it is told, not what it can do. Only add programs you trust. It gets a few variables such as `HOME` and `PATH` and the ones you name, not the agent's own credentials.
- **What a server says is outside content.** Its answers are marked as data that cannot give instructions, and a conversation that has read some cannot change settings afterwards. Descriptions of tools are read by the model as well. They are shortened and carry the server's name, but they are the server's words.
- **Changed tools are reported.** If a tool later describes itself differently or takes other arguments, you get a message and the audit log keeps the old and the new description. The tool stays in use until you take it off the list.
- **Actions are not repeated when a task resumes**, unless the server marks a tool as read-only or you list it in `repeatable`. A call that was cut off in the middle cannot be protected: Castellan cannot know whether it took effect, and says so.
- **A tool with an unusable description of its arguments is left out**, and `castellan mcp list` says why. The other tools of the server work.

## When something is wrong

`castellan mcp list` shows state, tools and reasons, `castellan doctor` checks every server, and the dashboard shows both under **System**. A server that fails or hangs affects no other. Castellan tries again after 1, 5, 15 and 60 seconds and then every 5 minutes, and tells you after the third failure.

- **The agents do not use the tools:** `allow_tools` may be empty. If you have edited an agent's file, Castellan does not touch it: add `mcp` to its line `tools: [...]`. `castellan mcp list` names the files.
- **The program was not found:** give the full path. The service does not read your shell's settings.
- **Not supported:** signing in through a browser (OAuth), the older SSE transport, and anything besides tools (prompts, resources, questions from the server).
