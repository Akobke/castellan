# Next steps

## For you

1. Create the Discord bot and a server: [docs/DISCORD.md](docs/DISCORD.md), about ten minutes.
2. Run the install command from the [README](README.md#install) on the machine it should live on.
3. Run `/setup` in the server, then send a direct message.
   For ChatGPT: install Codex, turn on device code sign-in in ChatGPT under Settings > Security, then `/login provider: chatgpt`.
4. Read `agent/personality.md` and `agent/instructions.md` in the configuration folder and make them yours.
5. Add your other Discord accounts: `castellan accounts add <id>`.

## The first release

1. Merge, and wait until the checks `tests` and `image` have passed on `main`'s last pull request.
2. In [CHANGELOG.md](CHANGELOG.md), replace "not yet released" with the date. The number must be the one in `pyproject.toml` and `castellan/__init__.py`.
3. Create and push the tag: `git tag v0.1.0 && git push origin v0.1.0`. GitHub tests the images again and publishes exactly those.
4. The package on GitHub is probably private at first: open it, **Package settings**, **Change visibility**, public. This cannot be undone.
5. On another machine: `docker compose pull`, without signing in to GitHub.

## For the project, in this order

1. Run against a real Discord server and fix what the simulation did not show.
2. Watch the first real usage limit and compare the reported reset time with what happens.
3. After two weeks: look at the tasks that failed the independent check (dashboard > Tasks > Failed) and adjust the prompts.
5. PostgreSQL, if one machine is not enough.
