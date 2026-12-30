#!/usr/bin/env python3
"""Runs before every start. Undoes a self-update that failed to start three times. Standard library only."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path


def main(home: Path, now: bool = False) -> str:
    file = home / "run" / "update.json"
    if not file.exists():
        return "no update pending"
    state = json.loads(file.read_text())
    if state["state"] != "pending":
        return state["state"]
    state["attempts"] += 1
    if now or state["attempts"] > 3:
        subprocess.run(["git", "reset", "--hard", state["previous"]], cwd=state["source"], check=True, stdout=subprocess.DEVNULL)
        db, copy = Path(state["db"]), Path(state["db_copy"])
        if db.exists() and copy.exists() and version(db) != version(copy):
            for suffix in ("-wal", "-shm"):
                Path(str(db) + suffix).unlink(missing_ok=True)
            shutil.move(db, str(db) + ".failed-update")
            shutil.copy(copy, db)
        config, saved = Path(state.get("config", "")), Path(state.get("config_copy", ""))
        if (saved / "VERSION").is_file() and layout(config) != layout(saved):  # the update changed the configuration's layout
            shutil.move(config, f"{config}.failed-update-{int(time.time())}")
            shutil.copytree(saved, config)
        state["state"] = "rolled_back"
    file.write_text(json.dumps(state))
    return state["state"]


def layout(folder: Path) -> str:
    file = folder / "VERSION"
    return file.read_text().strip() if file.is_file() else ""


def data_dir() -> Path:
    """The same rules as castellan/config.py."""
    env = os.environ
    if env.get("CASTELLAN_DATA_DIR"):
        return Path(env["CASTELLAN_DATA_DIR"]).expanduser()
    if env.get("CASTELLAN_HOME"):
        return Path(env["CASTELLAN_HOME"]).expanduser() / "data"
    return Path(env.get("XDG_DATA_HOME") or Path.home() / ".local/share").expanduser() / "castellan"


def version(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        print("bootguard:", main(data_dir(), "--now" in sys.argv), file=sys.stderr)
    except Exception as exc:  # never block the start
        print("bootguard failed:", exc, file=sys.stderr)
