#!/usr/bin/env python3
"""Runs before every start and undoes an update that failed to start three times. Standard library only: it must work when Castellan does not.

  bootguard.py              before a start: count the attempt, undo the update after the third
  bootguard.py --now        undo the update that just failed its checks (update.sh)
  bootguard.py --rollback   undo the last update on request, also when it had worked (update.sh --rollback)
  bootguard.py --check      say which version --rollback would return to
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

NOT_CARRIED = ("web_sessions", "settings")  # logins, and the program's own notes about the undone version


def main(home: Path, mode: str = "") -> str:
    file = home / "run" / "update.json"
    if not file.exists():
        return "no update pending"
    state = json.loads(file.read_text())
    undoable = ("pending", "good") if mode else ("pending",)
    if mode == "--now" and state["state"] in ("rolled_back", "reported"):  # the third failed start was faster
        return "\n".join(["rolled_back", *state.get("report", [])])
    if mode in ("--check", "--rollback"):
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=state["source"], check=True, capture_output=True, text=True).stdout.strip()
        if head != state["commit"]:
            return f"the installed version {head[:7]} is not the one of the last update"
    if state["state"] not in undoable:
        return state["state"]
    if mode == "--check":
        return f"would return to {state['previous']}"
    state["attempts"] += 1
    if mode or state["attempts"] > 3:
        subprocess.run(["git", "reset", "--hard", state["previous"]], cwd=state["source"], check=True, stdout=subprocess.DEVNULL)
        report = [restore_database(Path(state["db"]), Path(state["db_copy"]), state.get("counts", {}))]
        report += restore_config(Path(state.get("config", "")), Path(state.get("config_copy", "")), everything=mode == "--now")
        state.update(state="rolled_back", report=report, reason={"--now": "failed its checks", "--rollback": "was undone on request"}.get(mode, "did not start"))
    replace(file, json.dumps(state))
    return "\n".join([state["state"], *state.get("report", [])])


def replace(file: Path, text: str) -> None:
    part = file.with_suffix(".part")
    part.write_text(text)
    os.replace(part, file)


# Database
def restore_database(db: Path, copy: Path, counts: dict) -> str:
    """Keep the live database if it is whole and the old version can read it: it holds everything that arrived since. Otherwise return to the copy made
    before the update and carry over what is newer. The replaced file always stays."""
    if not copy.exists():
        return "The database stayed as it is; there was no copy to compare it with."
    if db.exists() and sound(db, counts) and version(db) == version(copy):
        return "The database stayed as it is, with everything that arrived since the update."
    work, aside = db.with_name(db.name + ".restoring"), db.with_name(f"{db.name}.failed-update-{int(time.time())}")
    for suffix in ("", "-wal", "-shm"):
        Path(f"{work}{suffix}").unlink(missing_ok=True)
    shutil.copy(copy, work)
    if not db.exists():
        os.replace(work, db)
        return "The database was missing and was restored from the copy made before the update."
    for suffix in ("", "-wal", "-shm"):  # together, so that nothing in the write-ahead log is lost
        if Path(f"{db}{suffix}").exists():
            os.replace(f"{db}{suffix}", f"{aside}{suffix}")
    try:
        new, problems = carry_over(aside, work)
    except sqlite3.Error as exc:
        new, problems = {}, [str(exc)]
    os.chmod(work, 0o600)
    os.replace(work, db)
    text = "The database was restored from the copy made before the update. "
    text += "Carried over: " + (", ".join(f"{n} new {t}" for t, n in new.items()) or "nothing new") + "."
    if problems:
        text += " NOT carried over: " + "; ".join(problems) + "."
    return f"{text} The replaced file is {aside}"


def carry_over(source: Path, target: Path) -> tuple[dict, list]:
    """Copy rows that are new or changed in `source`, in the columns that both layouts have."""
    conn, new, problems = sqlite3.connect(target, isolation_level=None), {}, []
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("ATTACH ? AS failed", (str(source),))
        tables = [r[0] for r in conn.execute("SELECT name FROM main.sqlite_master WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL%' AND name NOT LIKE 'sqlite_%'")]
        for table in tables:
            if table in NOT_CARRIED or "_fts" in table:
                continue
            info = conn.execute(f'PRAGMA main.table_info("{table}")').fetchall()
            there = {r[1] for r in conn.execute(f'PRAGMA failed.table_info("{table}")')}
            key, names = [r[1] for r in info if r[5]], [r[1] for r in info if r[1] in there]
            if not key or not set(key) <= set(names):
                problems.append(f"{table} (the update changed its layout)")
                continue
            columns, rest = ", ".join(f'"{n}"' for n in names), [n for n in names if n not in key]
            changed = " OR ".join(f'"{table}"."{n}" IS NOT excluded."{n}"' for n in rest)
            then = "UPDATE SET " + ", ".join(f'"{n}"=excluded."{n}"' for n in rest) + f" WHERE {changed}" if rest else "NOTHING"
            conn.execute("BEGIN")
            try:
                before = conn.execute(f'SELECT COUNT(*) FROM main."{table}"').fetchone()[0]
                conn.execute(f'INSERT INTO main."{table}" ({columns}) SELECT {columns} FROM failed."{table}" WHERE true '
                             f'ON CONFLICT ({", ".join(chr(34) + k + chr(34) for k in key)}) DO {then}')
                if added := conn.execute(f'SELECT COUNT(*) FROM main."{table}"').fetchone()[0] - before:
                    new[table] = added
                conn.execute("COMMIT")
            except sqlite3.Error as exc:
                conn.execute("ROLLBACK")
                problems.append(f"{table} ({exc})")
        if conn.execute("PRAGMA main.integrity_check").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("the restored database is damaged")
    finally:
        conn.close()
    return new, problems


def sound(path: Path, counts: dict) -> bool:
    """Readable, and with at least as many rows as before in the tables that only grow."""
    try:
        conn = sqlite3.connect(path)
        try:
            return conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok" and all(
                conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] >= n for table, n in counts.items())
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def version(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


# Configuration
def restore_config(config: Path, saved: Path, everything: bool) -> list[str]:
    """Go back if the update changed the layout. Right after a failed update, also if it changed any file. The replaced folder stays."""
    if not (saved / "VERSION").is_file() or not (contents(config) != contents(saved) if everything else layout(config) != layout(saved)):
        return ["The configuration stayed as it is."]
    aside = f"{config}.failed-update-{int(time.time())}"
    if config.exists():
        shutil.move(config, aside)
    shutil.copytree(saved, config)
    return [f"The configuration was restored. The replaced folder is {aside}"]


def contents(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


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


if __name__ == "__main__":
    asked = next((a for a in sys.argv[1:] if a in ("--now", "--rollback", "--check")), "")
    try:
        said = main(data_dir(), asked)
    except Exception as exc:  # before a start this never gets in the way
        print("bootguard failed:", exc, file=sys.stderr)
        sys.exit(1 if asked else 0)
    if asked:
        print(said)
        sys.exit(0 if said.startswith("rolled_back" if asked != "--check" else "would") else 1)
    print("bootguard:", said, file=sys.stderr)
