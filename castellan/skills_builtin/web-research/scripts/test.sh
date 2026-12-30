#!/usr/bin/env bash
cd "$(dirname "$0")" && echo '{"urls":["ftp://x"]}' | python3 check_links.py | grep -q INVALID
