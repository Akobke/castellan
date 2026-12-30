import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from castellan import backup, db as dbmod
from castellan.config import Config
from castellan.db import MIGRATIONS, Database

ROOT = Path(__file__).resolve().parent.parent


def test_migrations_are_atomic_and_refuse_newer_schemas(tmp_path, monkeypatch):
    db = Database(tmp_path / "x.db")
    db.migrate()
    before = db.scalar("SELECT COUNT(*) FROM sqlite_master")
    monkeypatch.setattr(dbmod, "MIGRATIONS", dbmod.MIGRATIONS + ["CREATE TABLE extra (a); CREATE TABLE broken (;"])
    with pytest.raises(sqlite3.Error):
        db.migrate()
    db.close()
    db = Database(tmp_path / "x.db")
    assert db.scalar("PRAGMA user_version") == len(MIGRATIONS) and db.scalar("SELECT COUNT(*) FROM sqlite_master") == before
    db.execute("PRAGMA user_version=99")
    with pytest.raises(RuntimeError, match="newer"):
        db.migrate()


def test_transactions_roll_back(tmp_path):
    db = Database(tmp_path / "x.db")
    db.migrate()
    with pytest.raises(RuntimeError):
        with db.tx():
            db.set_setting("a", 1)
            raise RuntimeError
    assert db.setting("a") is None


async def test_a_database_error_fails_one_task_not_the_service(make_app):
    from tests.conftest import wait_state

    app = await make_app()
    real, broken = app.db.insert, [3]

    def insert(table, **values):
        if table == "routing_history" and broken[0]:
            broken[0] -= 1
            raise sqlite3.OperationalError("disk I/O error")
        return real(table, **values)
    app.db.insert = insert
    done = await wait_state(app, app.orchestrator.submit("x")["id"], "completed", "failed")
    assert done["state"] == "failed" and "disk I/O error" in done["error"]
    assert (await wait_state(app, app.orchestrator.submit("y")["id"], "completed", "failed"))["state"] == "completed"


async def test_backup_and_restore_round_trip(make_app, home):
    app = await make_app(start=False)
    app.cfg.secrets.set("DISCORD_TOKEN", "topsecret")
    await app.memory.add("Keep me", "fact")
    archive = backup.create(app.cfg)
    listing = subprocess.run(["tar", "tzf", archive], capture_output=True, text=True).stdout
    assert ".env" not in listing and archive.stat().st_mode & 0o077 == 0
    app.db.execute("DELETE FROM memories")
    app.db.close()
    safety = backup.restore(Config(home), archive)
    assert safety.exists()
    db = Database(home / "data/castellan.db")
    assert db.scalar("SELECT content FROM memories") == "Keep me"
    assert "topsecret" in (home / "data/secrets/castellan.env").read_text()
    assert "Keep me" in json.loads(backup.export(Config(home)))["memories"][0]["content"]


def test_damaged_archive_changes_nothing(home, tmp_path):
    cfg = Config(home)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.migrate()
    db.set_setting("x", 1)
    db.close()
    bad = tmp_path / "bad.tar.gz"
    bad.write_bytes(b"not an archive")
    with pytest.raises(Exception):
        backup.restore(cfg, bad)
    assert Database(cfg.db_path).setting("x") == 1


# Self-update
def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def source(tmp_path):
    """A tiny stand-in for the installation, so the real checkout is never touched."""
    path = tmp_path / "install"
    (path / "scripts").mkdir(parents=True)
    (path / "scripts/bootguard.py").write_text((ROOT / "scripts/bootguard.py").read_text())
    (path / "code.py").write_text("VALUE = 1\n")
    (path / "test_code.py").write_text("import code_check\n")
    (path / "code_check.py").write_text("")
    (path / "test_code.py").write_text("def test_value():\n    ns = {}\n    exec(open('code.py').read(), ns)\n    assert ns['VALUE'] > 0\n")
    git(path, "init", "-b", "main")
    git(path, "add", "-A")
    git(path, "commit", "-m", "one")
    return path


async def test_self_update_needs_tests_approval_and_can_roll_back(make_app, source):
    app = await make_app(start=False)
    dev = app.selfdev
    dev.source = source
    ident = (await dev.start()).split()[1]
    tree = app.cfg.home / "dev" / ident
    (tree / "code.py").write_text("VALUE = -1\n")
    assert "tests fail" in await dev.propose(ident, "Break it")
    (tree / "code.py").write_text("VALUE = 2\n")
    assert "owner has to approve" in await dev.propose(ident, "Improve it")
    assert "VALUE = 1" in (source / "code.py").read_text()
    await dev.apply("owner")
    assert "VALUE = 2" in (source / "code.py").read_text()
    await dev.rollback("owner")
    assert "VALUE = 1" in (source / "code.py").read_text()


async def test_an_update_that_never_starts_is_undone(make_app, source, home):
    app = await make_app(start=False)
    dev = app.selfdev
    dev.source = source
    ident = (await dev.start()).split()[1]
    (home / "data/dev" / ident / "code.py").write_text("VALUE = 3\n")
    await dev.propose(ident, "Crashes on start")
    await dev.apply("owner")
    app.db.execute("PRAGMA user_version=42")  # as if the update had migrated the database
    app.db.close()
    outputs = [subprocess.run([sys.executable, home / "data/run/bootguard.py"], capture_output=True, text=True).stderr for _ in range(4)]
    assert "pending" in outputs[2] and "rolled_back" in outputs[3]
    assert "VALUE = 1" in (source / "code.py").read_text()
    assert Database(home / "data/castellan.db").scalar("PRAGMA user_version") == len(MIGRATIONS)


def test_cli_and_doctor(home):
    def run(*args, stdin=""):
        return subprocess.run([sys.executable, "-m", "castellan", *args], cwd=ROOT, input=stdin, capture_output=True, text=True)
    assert run("init").returncode == 0
    assert run("set-password", "--stdin", stdin="a long password\n").returncode == 0
    assert run("set-password", "--stdin", stdin="short\n").returncode == 1
    assert run("config", "set", "limits.max_turns", "9").returncode == 0
    assert run("config", "get", "limits.max_turns").stdout.strip() == "9"
    assert "Queued" in run("task", "do something").stdout
    run("config", "set", "claude.command", "/nonexistent/claude")
    results = {r["check"]: r for r in json.loads(run("doctor", "--json").stdout)}
    assert results["Provider claude"]["status"] == "fail" and results["Database"]["status"] == "ok" and results["Dashboard password" if "Dashboard password" in results else "Database"]
