#!/usr/bin/env bash
# Read-only Docker overview.
command -v docker >/dev/null || { echo "Docker is not installed."; exit 1; }
docker info >/dev/null 2>&1 || { echo "The Docker daemon is not reachable. Is it running, and may this user use it?"; exit 1; }
echo "== Containers"
docker ps -a --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}'
echo; echo "== Restarting, unhealthy or out of memory"
ids=$(docker ps -aq)
if [ -n "$ids" ]; then
  # shellcheck disable=SC2086
  docker inspect --format '{{.Name}} restarts={{.RestartCount}} state={{.State.Status}} exit={{.State.ExitCode}} oom={{.State.OOMKilled}} health={{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' $ids |
    grep -Ev 'restarts=0 state=(running|exited exit=0|created).*oom=false health=(none|healthy)$' || echo "none"
else echo "none"; fi
echo; echo "== Load"
[ -n "$(docker ps -q)" ] && docker stats --no-stream --format 'table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.NetIO}}'
echo; echo "== Disk"
docker system df
