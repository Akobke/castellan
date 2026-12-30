#!/usr/bin/env bash
# Tries an image the way a user would, with compose.yaml, but with a volume, a project and a port of its own. Removes them at the end.
#   docker/check.sh <image> [browser]
set -euo pipefail
image=$1 variant=${2:-plain}
cd "$(dirname "${BASH_SOURCE[0]}")/.."
name="castellan-check-$variant-$$" port=${PORT:-18787}
work=$(mktemp -d)
cat > "$work/check.yaml" <<YAML
services:
  castellan:
    image: $image
    pull_policy: never
    ports: !override ["127.0.0.1:$port:8787"]
volumes:
  data:
    name: $name
YAML
files=(-f compose.yaml); [ "$variant" = plain ] || files+=(-f "compose.$variant.yaml")
compose() { docker compose -p "$name" "${files[@]}" -f "$work/check.yaml" "$@"; }
inside() { compose exec -T castellan "$@"; }
finish() {
  code=$?
  [ $code = 0 ] || compose logs --tail 60 || true
  compose down -v -t 5 >/dev/null 2>&1 || true
  rm -rf "$work"
  exit $code
}
trap finish EXIT
say() { printf '\n== %s\n' "$*"; }
fail() { echo "FAILED: $*" >&2; exit 1; }
api() { curl -fsS -m 10 -b "$work/cookies" -c "$work/cookies" -H "X-Castellan: 1" -H "Content-Type: application/json" "$@"; }
site="http://127.0.0.1:$port"
answers() { for _ in $(seq 60); do api "$site/api/session" >/dev/null 2>&1 && return; sleep 0.5; done; fail "the dashboard does not answer"; }
sql() { compose run --rm -T --no-deps --entrypoint python castellan -c "import sqlite3; c = sqlite3.connect('/data/castellan/data/castellan.db', isolation_level=None); c.executescript('''$1''')"; }

say "start on an empty volume, and wait until Docker calls it healthy"
compose up -d --wait --wait-timeout 90 --no-build
answers
[ "$(docker port "$(compose ps -q castellan)")" = "8787/tcp -> 127.0.0.1:$port" ] || fail "the port is open to others"

say "the image contains no Claude Code, Codex, Git history or test files, and the agent cannot change the program"
# shellcheck disable=SC2016  # these expand inside the container
inside sh -c '! command -v claude && ! command -v codex && [ ! -e /opt/castellan/.git ] && [ ! -e /opt/castellan/tests ] && [ "$(id -u)" = 1000 ] && [ ! -w /opt/castellan/castellan/app.py ]'
refusal=$(inside castellan self-update rollback 2>&1) && fail "self-update worked"
[[ $refusal == *"pull a new image"* ]] || fail "self-update is not refused"

say "set the first password and sign in"
printf 'a-password-for-checks\n' | inside castellan set-password --stdin
sleep 3  # the running agent looks for new credentials every two seconds
api -d '{"password": "a-password-for-checks"}' "$site/api/login" >/dev/null
api "$site/api/system" >/dev/null

say "castellan verify and doctor"
inside castellan verify
inside castellan doctor > "$work/doctor" || true
grep -i service "$work/doctor" | grep -q container || { cat "$work/doctor"; fail "doctor does not know the container"; }

say "chat without Claude Code: a stand-in for Ollama answers"
compose exec -T -d castellan python -c "
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class Ollama(BaseHTTPRequestHandler):
    def send(self, data):
        body = json.dumps(data).encode() + b'\n'
        self.send_response(200); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        self.send({'version': '1'} if self.path.endswith('version') else {'models': [{'name': 'small', 'capabilities': ['completion', 'tools'], 'details': {'context_length': 32000}}]})
    def do_POST(self):
        self.rfile.read(int(self.headers['Content-Length']))
        self.send({'message': {'content': 'The harbour is open.'}, 'done': True, 'prompt_eval_count': 1, 'eval_count': 1})
ThreadingHTTPServer(('127.0.0.1', 11434), Ollama).serve_forever()"
answered() { api "$site/api/chat" | grep -q "The harbour is open"; }
inside curl -fsS --retry 20 --retry-delay 1 --retry-connrefused http://127.0.0.1:11434/api/version >/dev/null
inside castellan config set agent.name Beacon  # a change also makes the agent look at its providers again
sleep 4
api -d '{"text": "Is the harbour open?"}' "$site/api/chat" >/dev/null
for _ in $(seq 80); do answered && break; sleep 0.5; done
answered || { api "$site/api/chat"; fail "no answer without Claude Code"; }

if [ "$variant" = browser ]; then
  say "open a page in the browser"
  inside python - <<'PY'
import asyncio, sys
sys.path.insert(0, "/opt/castellan")
from pathlib import Path
from castellan.browser import Browser
from castellan.bus import Bus
from castellan.config import Config

async def main():
    browser = Browser(Config(Path("/tmp/browser-check")), Bus())
    session = await browser._session("check")
    page = session["context"].pages[0]
    await page.goto("data:text/html,<title>It works</title>")
    assert await page.title() == "It works"
    await browser.stop()

asyncio.run(main())
PY
  grep -i browser "$work/doctor" | grep -q "Chromium is installed" || { cat "$work/doctor"; fail "doctor does not find the browser"; }
fi

say "leave stand-ins for a program and a sign-in in the home folder"
inside sh -c 'echo signed-in > ~/.claude.json && printf "#!/bin/sh\necho 1.0\n" > ~/.local/bin/claude && chmod +x ~/.local/bin/claude'

say "it comes back after a crash and after a restart from the dashboard"
starts() { docker inspect -f '{{.RestartCount}}' "$(compose ps -q castellan)"; }
sleep 10  # Docker's restart policy starts to apply after ten seconds
inside pkill -9 -f 'castellan serve' || true
for _ in $(seq 40); do [ "$(starts)" -ge 1 ] && break; sleep 0.5; done
[ "$(starts)" -ge 1 ] || fail "Docker did not start it again after a crash"
answers
api -X POST "$site/api/restart" >/dev/null
for _ in $(seq 80); do [ "$(starts)" -ge 2 ] && break; sleep 0.5; done
[ "$(starts)" -ge 2 ] || fail "it did not restart on request"
answers

say "replace the container: settings, password and home folder are still there"
old=$(compose ps -q castellan)
compose stop
[ "$(docker inspect -f '{{.State.ExitCode}}' "$old")" = 0 ] || fail "it did not stop by itself in time"
compose rm -f
compose up -d --wait --wait-timeout 90 --no-build
[ "$old" != "$(compose ps -q castellan)" ] || fail "the container is the same"
api -d '{"password": "a-password-for-checks"}' "$site/api/login" >/dev/null
api "$site/api/session" | grep -q Beacon
answered || fail "the chat is gone"
# shellcheck disable=SC2016
inside sh -c 'grep -q signed-in ~/.claude.json && [ "$(claude)" = 1.0 ]'

say "a database from an older version is backed up before it is upgraded"
compose stop
sql "DROP TABLE mcp_tools; ALTER TABLE outbox DROP COLUMN sent_id; PRAGMA user_version=3"
compose up -d --wait --wait-timeout 90 --no-build
saved=$(inside sh -c 'ls /data/castellan/data/backups/before-upgrade-from-v3-*')

say "a database from a newer version is refused, and the backup brings the old state back"
compose stop
sql "PRAGMA user_version=99"
compose run --rm -T --no-deps castellan serve > "$work/refused" 2>&1 && fail "a newer database was accepted"
grep -q "newer than this build" "$work/refused" || { cat "$work/refused"; fail "no clear reason"; }
compose run --rm -T --no-deps castellan restore "$saved"
compose up -d --wait --wait-timeout 90 --no-build
api -d '{"password": "a-password-for-checks"}' "$site/api/login" >/dev/null
inside castellan verify

say "all good"
