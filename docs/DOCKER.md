# Castellan in a container

**A container can only look after itself.** Its shell, files and services are those of the container, not of your server. To have the agent administer the whole machine, use the [normal installation](../README.md#install); it stays the recommended one. The container suits you if you want the agent for chat, research, projects and scheduled work, kept apart from the rest of the machine.

## Start

You need a current Docker (25 or newer) with Compose.

```bash
git clone https://github.com/Akobke/castellan.git && cd castellan
```

```bash
docker compose up -d
```

This takes the published image, or builds it from the folder if there is none yet. Then set the first password; until you do, nobody can sign in:

```bash
docker compose exec castellan castellan set-password
```

The dashboard is at http://127.0.0.1:8787. Only this machine can reach it. From another computer: `ssh -L 8787:127.0.0.1:8787 you@server`.

Every command of these documents works with `docker compose exec castellan` in front, for example `docker compose exec castellan castellan doctor`.

## Give it a model

**Claude Code is not in the image.** Anthropic sets conditions for shipping it inside other products, so you install the original yourself. It goes into the volume and stays there:

```bash
docker compose exec castellan bash -c 'curl -fsSL https://claude.ai/install.sh | bash'
```

```bash
docker compose exec castellan claude auth login
```

**Codex**, for a ChatGPT plan, is left out as well, to keep the image small and its updates in your hands:

```bash
docker compose exec castellan sh -c 'curl -fsSL https://chatgpt.com/codex/install.sh | sh'
```

Then sign in under **Models** in the dashboard, or with `/login` in Discord.

Castellan works without either of them, with Ollama or OpenRouter. For **Ollama on the host**, create `compose.override.yaml` next to `compose.yaml`; Compose reads it by itself:

```yaml
services:
  castellan:
    extra_hosts: ["host.docker.internal:host-gateway"]
```

Then run `docker compose up -d` and `docker compose exec castellan castellan config set ollama.url http://host.docker.internal:11434`. On Linux, Ollama must also listen on Docker's network (`OLLAMA_HOST`), not only on 127.0.0.1.

Discord: `docker compose exec castellan castellan set-secret DISCORD_TOKEN`, then [DISCORD.md](DISCORD.md). The bot connects within seconds; after replacing a working token, run `docker compose restart`. Do not put credentials into `compose.yaml` or `.env`: anyone who may use Docker can read them there.

## What stays

Everything is in the volume `castellan-data`, inside the container `/data`:

| Folder | Content |
|---|---|
| `/data/castellan` | configuration, database, records, credentials, logs, the agent's working folder |
| `/data/home` | the agent's home folder: Claude Code, Codex and their sign-ins |

Replacing the container keeps all of it. `docker compose down -v` deletes it. Programs installed anywhere else are gone with the container, and the agent has no root rights to install system packages. If it needs some, make an image of your own that starts with `FROM ghcr.io/akobke/castellan:latest`, `USER root`, and ends with `USER castellan`.

To use a folder of the host instead of the volume, it must belong to user 1000: `sudo chown -R 1000:1000 <folder>`.

A backup is made every night in the volume. To copy the backups out:

```bash
docker compose cp castellan:/data/castellan/data/backups ./castellan-backups
```

They contain no credentials and no sign-ins.

## Update

```bash
docker compose pull && docker compose up -d
```

If you built the image yourself: `git pull`, then `docker compose up -d --build`. `update.sh` and the agent's changes to its own code are off in a container, and nothing goes back by itself after a bad update.

To decide yourself when to move, write a version to a file `.env` next to `compose.yaml`:

```
CASTELLAN_VERSION=0.1.0
```

## Go back to an earlier version

If the new version did not change the database, set `CASTELLAN_VERSION` to the earlier version and run `docker compose up -d`.

If it did, the earlier version refuses to start and `docker compose logs` says that the database is newer. The new version made a backup before it changed anything. **What arrived after that backup is not in it**, but the state you leave is saved as well (`before-restore-...`).

1. Set `CASTELLAN_VERSION` to the earlier version in `.env`.
2. Stop, and find the backup:

   ```bash
   docker compose stop
   ```

   ```bash
   docker compose run --rm --entrypoint ls castellan /data/castellan/data/backups
   ```

3. Restore it with the earlier version, and start:

   ```bash
   docker compose run --rm castellan restore /data/castellan/data/backups/before-upgrade-from-v3-20261230-120000.tar.gz
   ```

   ```bash
   docker compose up -d
   ```

## With a browser

The variant with Chromium is more than twice as large. Write this to `.env`, and all commands above use it:

```
COMPOSE_FILE=compose.yaml:compose.browser.yaml
```

## Under a name of your own

Behind a reverse proxy, allow the name: `docker compose exec castellan castellan config set dashboard.allowed_hosts '["castellan.example.org"]'`. Let the proxy do HTTPS; the dashboard itself has none. The proxy runs on the same host, or in the same Compose network at `castellan:8787` (then allow the name `castellan` too, unless the proxy passes the original one on).

`dashboard.host` and `dashboard.port` have no effect here. To use another port of the host, change the middle number in `compose.yaml`. **Do not remove `127.0.0.1` there** unless the network is yours alone: Docker opens published ports past most firewalls.

To Castellan, all visitors through Docker's network can look like one. Five wrong passwords from anyone may lock the sign-in for 15 minutes for everybody.

## More access to the host

All of this is off, and each item takes away part of the separation. Put it into `compose.override.yaml` only if you want exactly that.

| Option | What it means |
|---|---|
| `volumes: ["/srv/projects:/projects"]` | The agent can read and change that folder. Add `:ro` to only read. |
| `volumes: ["/var/run/docker.sock:/var/run/docker.sock"]` and `group_add` with the number of the group `docker` | **Root on the host.** Whoever can use this socket can start a container that controls the whole machine. So can anyone who misleads the agent. |
| `network_mode: host` | The container shares the host's network, also services that listen on 127.0.0.1. Castellan then listens on **every** address of the host at port 8787. |
| `privileged: true` | No separation worth the name. If you need this, use the normal installation. |

## When something is wrong

- `docker compose logs --tail 100`, and `docker compose exec castellan castellan doctor`.
- **"/data is not writable":** see "What stays" about folders of the host.
- **Times are wrong:** `docker compose exec castellan castellan config set scheduler.timezone Europe/Berlin`.
- **`unhealthy` in `docker compose ps`:** the dashboard does not answer. Docker only reports this; `docker compose restart` starts it again. When an essential part fails, Castellan ends itself and Docker starts it again.
- Stopping can take up to a minute, because running work is written down first.
