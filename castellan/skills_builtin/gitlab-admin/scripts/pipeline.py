#!/usr/bin/env python3
"""Latest pipelines and failed job logs. Reads {"project", "host", "ref"} from stdin. Read-only."""
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request


def token(host):
    if os.environ.get("GITLAB_TOKEN"):
        return os.environ["GITLAB_TOKEN"]
    try:
        out = subprocess.run(["glab", "config", "get", "token", "--host", urllib.parse.urlparse(host).netloc], capture_output=True, text=True)
        return out.stdout.strip()
    except FileNotFoundError:
        return ""


def clean(log):
    log = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", log)
    return re.sub(r"section_(start|end):\d+:[^\r\n]*\r?", "", log)


def main():
    args = json.loads(sys.stdin.read() or "{}")
    host = (args.get("host") or os.environ.get("GITLAB_HOST") or "https://gitlab.com").rstrip("/")
    host = host if "://" in host else f"https://{host}"
    base = f"{host}/api/v4/projects/{urllib.parse.quote(args['project'], safe='')}"
    secret = token(host)

    def get(path, raw=False):
        request = urllib.request.Request(base + path, headers={"PRIVATE-TOKEN": secret} if secret else {})
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read().decode(errors="replace")
        return body if raw else json.loads(body)

    query = "?per_page=5" + (f"&ref={urllib.parse.quote(args['ref'], safe='')}" if args.get("ref") else "")
    try:
        pipelines = get("/pipelines" + query)
    except urllib.error.HTTPError as exc:
        hint = "the project does not exist or the token cannot see it" if exc.code in (401, 403, 404) else exc.reason
        sys.exit(f"GitLab answered {exc.code}: {hint}{'' if secret else ' (no token is configured)'}")
    if not pipelines:
        sys.exit("No pipelines found.")
    for p in pipelines:
        print(f"#{p['id']} {p['status']:<9} {p['ref']} {p['sha'][:8]} {p['updated_at']} {p['web_url']}")
    failed = [j for j in get(f"/pipelines/{pipelines[0]['id']}/jobs?per_page=100") if j["status"] == "failed"]
    for job in failed[:5]:
        print(f"\n== {job['stage']}/{job['name']} failed ({job.get('failure_reason') or 'unknown reason'})")
        try:
            print("\n".join(clean(get(f"/jobs/{job['id']}/trace", raw=True)).splitlines()[-40:]))
        except urllib.error.HTTPError as exc:
            print(f"(log not available: {exc.code})")
    if not failed:
        print("\nNo failed jobs in the newest pipeline.")


if __name__ == "__main__":
    main()
