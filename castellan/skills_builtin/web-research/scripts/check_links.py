#!/usr/bin/env python3
"""Open each URL and report status, final address and title. Reads {"urls": [...]} from stdin."""
import html
import json
import re
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor


def check(url):
    if not re.match(r"https?://", url):
        return f"INVALID  {url}"
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; link check)"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = response.read(200_000).decode(errors="replace")
            title = re.search(r"<title[^>]*>(.*?)</title>", body, re.S | re.I)
            title = html.unescape(re.sub(r"\s+", " ", title[1])).strip()[:120] if title else ""
            moved = f"  -> {response.url}" if response.url.rstrip("/") != url.rstrip("/") else ""
            return f"{response.status}  {url}{moved}  {title}"
    except urllib.error.HTTPError as exc:
        note = " (may only refuse automated requests)" if exc.code in (401, 403, 429) else ""
        return f"{exc.code}  {url}{note}"
    except Exception as exc:
        return f"FAILED  {url}  {type(exc).__name__}: {exc}"


if __name__ == "__main__":
    urls = list(dict.fromkeys(json.loads(sys.stdin.read() or "{}").get("urls", [])))[:40]
    with ThreadPoolExecutor(8) as pool:
        print("\n".join(pool.map(check, urls)) or "No URLs given.")
