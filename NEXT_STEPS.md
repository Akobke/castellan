# Next steps

## For you

1. Create the Discord bot and a server: [docs/DISCORD.md](docs/DISCORD.md), about ten minutes.
2. Run the install command from the [README](README.md#install) on the machine it should live on.
3. Run `/setup` in the server, then send a direct message.
   For ChatGPT: install Codex, turn on device code sign-in in ChatGPT under Settings > Security, then `/login provider: chatgpt`.
4. Read `agent/personality.md` and `agent/instructions.md` in the configuration folder and make them yours.
5. If members of your server should use it, make sure Ollama runs, or enable OpenRouter with limits.

## For the project, in this order

1. Run against a real Discord server and fix what the simulation did not show.
2. Watch the first real usage limit and compare the reported reset time with what happens.
3. After two weeks: look at the tasks that failed the independent check (dashboard > Tasks > Failed) and adjust the prompts.
4. A sandbox (container) in which members can run code.
5. PostgreSQL, if one machine is not enough.
