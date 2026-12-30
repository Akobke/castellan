---
name: docker-admin
description: Inspect, deploy, update, debug and clean up Docker containers, images, volumes and Compose stacks. Use for anything involving Docker on this host.
tools:
  - name: report
    description: One-call overview of the Docker host - containers with health and restart counts, images, disk use, and recent problems. Read-only.
    script: scripts/report.sh
---

# Docker administration

Start with the `docker_admin__report` tool. It shows what runs, what is unhealthy or restarting, and what uses disk.

## Debugging a container
1. `docker inspect --format '{{json .State}}' NAME` gives the exit code, OOMKilled and the health log.
   Exit 137 with OOMKilled=true is the memory limit; 137 without it is an outside kill; 126 and 127 are a bad entrypoint.
2. `docker logs --tail 200 --timestamps NAME`. Add `--since` for a time window.
3. Compare the running configuration with its Compose file before changing anything: `docker compose -f FILE config`.
4. Networking: `docker network inspect NET`, then test from inside with `docker exec NAME getent hosts OTHER`.
   Containers reach each other by service name only on user-defined networks.

## Deploying and updating
- Prefer a Compose file in a versioned folder over long `docker run` commands. Pin image tags; avoid `latest`.
- Note the current image digest first (`docker inspect --format '{{.Image}}' NAME`), so you can go back.
- `docker compose pull && docker compose up -d`, then wait for healthy and check the logs. If it fails, restore the old tag.
- Publish ports on 127.0.0.1 unless the owner wants them reachable. Docker's port rules bypass ufw.

## Data safety
- `docker volume ls` and `docker compose down` are safe. `docker compose down -v`, `docker volume rm` and `docker system prune --volumes`
  delete data for good. Back a volume up first:
  `docker run --rm -v VOL:/data:ro -v "$PWD":/out alpine tar czf /out/VOL.tgz -C /data .`
- To recover disk: `docker image prune -a` and `docker builder prune` only remove what can be downloaded or built again.
