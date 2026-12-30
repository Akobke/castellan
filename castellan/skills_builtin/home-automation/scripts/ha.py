#!/usr/bin/env python3
"""Home Assistant REST client for the states and call tools. Reads JSON arguments from stdin."""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request


def main():
    args = json.loads(sys.stdin.read() or "{}")
    base, token = os.environ.get("HASS_URL", "").rstrip("/"), os.environ.get("HASS_TOKEN", "")
    if not base or not token:
        sys.exit("HASS_URL and HASS_TOKEN are not set for the Castellan service.")

    def api(path, body=None):
        request = urllib.request.Request(f"{base}/api{path}", data=None if body is None else json.dumps(body).encode(),
                                         headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            sys.exit(f"Home Assistant answered {exc.code}: {exc.read().decode(errors='replace')[:300]}")
        except OSError as exc:
            sys.exit(f"Home Assistant is not reachable at {base}: {exc}")

    def line(s):
        a = s["attributes"]
        return f"{s['entity_id']}  {s['state']}{a.get('unit_of_measurement', '')}  {a.get('friendly_name', '')}"

    if "service" in args:
        if not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", args["service"]) or not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", args["entity_id"]):
            sys.exit("service and entity_id look like domain.name")
        before = api(f"/states/{args['entity_id']}")  # also proves that the entity exists
        api("/services/" + args["service"].replace(".", "/"), {**(args.get("data") or {}), "entity_id": args["entity_id"]})
        time.sleep(1.5)
        after = api(f"/states/{args['entity_id']}")
        print(f"Before: {line(before)}\nAfter:  {line(after)}")
        return
    needle = args.get("search", "").lower()
    found = [line(s) for s in api("/states") if needle in s["entity_id"].lower() or needle in str(s["attributes"].get("friendly_name", "")).lower()]
    print("\n".join(sorted(found)[:200]) or "No matching entities.")
    if len(found) > 200:
        print(f"({len(found) - 200} more; narrow the search)")


if __name__ == "__main__":
    main()
