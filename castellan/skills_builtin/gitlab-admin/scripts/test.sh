#!/usr/bin/env bash
# Offline check of the log cleaner.
cd "$(dirname "$0")" && PYTHONDONTWRITEBYTECODE=1 python3 -c '
from pipeline import clean
assert clean("section_start:1:x\r\x1b[31mboom\x1b[0m") == "boom", repr(clean("section_start:1:x\r\x1b[31mboom\x1b[0m"))'
