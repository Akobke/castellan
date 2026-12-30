#!/usr/bin/env python3
"""Runs before every start. Undoes a self-update that failed to start three times. Standard library only."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path


def main(home: Path) -> str:
    file = home / "run" / "update.json"
    if not file.exists():
        return "no update pending"
    state = json.loads(file.read_text())
    if state["state"] != "pending":
        return state["state"]
    state["attempts"] += 1
    if state["attempts"] > 3:
        subprocess.run(["git", "reset", "--hard", state["previous"]], cwd=state["source"], check=True, stdout=subprocess.DEVNULL)
        db, copy = Path(state["db"]), Path(state["db_copy"])
        if db.exists() and copy.exists() and version(db) != version(copy):
            for suffix in ("-wal", "-shm"):
                Path(str(db) + suffix).unlink(missing_ok=True)
            shutil.move(db, str(db) + ".failed-update")
            shutil.copy(copy, db)
        state["state"] = "rolled_back"
    file.write_text(json.dumps(state))
    return state["state"]


def version(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


if __name__ == "__main__":
    base = Path(os.environ.get("CASTELLAN_HOME") or Path.home() / ".castellan").expanduser()
    try:
        print("bootguard:", main(base), file=sys.stderr)
    except Exception as exc:  # never block the start
        print("bootguard failed:", exc, file=sys.stderr)
