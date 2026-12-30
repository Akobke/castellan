"""update.sh with a running agent: a good version, one that does not start, one that starts but cannot chat. systemd is played by a script."""
import json
import os
import socket
import sqlite3
import tarfile
import time

import pytest

from castellan.db import MIGRATIONS
from castellan import backup, verify
from tests.test_install import ROOT, place, run  # noqa: F401  (a fixture)

SYSTEMCTL = """#!/bin/bash
# start, stop and restart of one service that is started again whenever it ends
pid="$HOME/service.pid"
stop() { if [ -f "$pid" ]; then touch "$HOME/stopping"; pkill -TERM -P "$(cat "$pid")"; while kill -0 "$(cat "$pid")" 2>/dev/null; do sleep 0.05; done; rm -f "$pid"; fi; }
case "$1" in stop|restart) stop ;; esac
case "$1" in start|restart)
  rm -f "$HOME/stopping"
  ( while [ ! -f "$HOME/stopping" ]; do CASTELLAN_SERVICE=1 "$AGENT/scripts/run.sh"; sleep 0.1; done ) >> "$HOME/service.log" 2>&1 < /dev/null &
  echo $! > "$pid" ;;
esac
"""
SECRET = "OPENROUTER_API_KEY=not-a-real-key-1234567890\n"


class Live:
    def __init__(self, place, tmp_path):
        self.target, self.home, self.env, _ = place
        self.source, self.data = tmp_path / "published", self.home / ".local/share/castellan"
        tools = tmp_path / "tools"
        tools.mkdir()
        for name, text in {"systemctl": SYSTEMCTL, "uname": "#!/bin/sh\necho Linux\n", "sudo": '#!/bin/sh\nexec "$@"\n'}.items():
            (tools / name).write_text(text)
            (tools / name).chmod(0o755)
        (tmp_path / "unit").write_text("")
        self.env |= {"PATH": f"{tools}:{self.env['PATH']}", "AGENT": str(self.target), "CASTELLAN_UNIT": str(tmp_path / "unit"), "CASTELLAN_UPDATE_WAIT": "15"}
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        self.agent("init")
        self.agent("config", "set", "dashboard.port", str(self.port))
        self.agent("config", "set", "agent.name", "Beacon")
        (self.data / "secrets").mkdir(exist_ok=True)
        (self.data / "secrets/castellan.env").write_text(SECRET)
        (self.data / "artifacts").mkdir(exist_ok=True)
        (self.data / "artifacts/chart.png").write_bytes(b"picture")
        (self.data / "skills/tide").mkdir(parents=True)
        (self.data / "skills/tide/SKILL.md").write_text("---\nname: tide\ndescription: Reads tide tables\n---\nLook it up.\n")
        now = time.time()
        with self.db() as db:
            db.execute("INSERT INTO conversations(id, channel, external_id, title, created, updated) VALUES ('c1', 'dashboard', 'x', 'Harbour', ?, ?)", (now, now))
            db.execute("INSERT INTO messages(conversation_id, role, content, created) VALUES ('c1', 'user', 'before the update', ?)", (now,))
            db.execute("INSERT INTO memories(kind, content, created, updated) VALUES ('fact', 'The lamp is green', ?, ?)", (now, now))
            db.execute("INSERT INTO projects(id, slug, name, created, updated) VALUES ('p1', 'pier', 'Pier', ?, ?)", (now, now))
        db.close()
        run("systemctl", "start", env=self.env)
        self.before = self.head()
        until = time.time() + 20
        while not (self.data / "run/status.json").exists() and time.time() < until:
            time.sleep(0.1)

    def db(self):
        return sqlite3.connect(self.data / "castellan.db")

    def ask(self, sql):
        db = self.db()
        try:
            return [r[0] for r in db.execute(sql)]
        finally:
            db.close()

    def agent(self, *args, ok=True):
        return run(self.target / "scripts/castellan.sh", *args, env=self.env, ok=ok).stdout

    def head(self):
        return run("git", "rev-parse", "HEAD", cwd=self.target, env=self.env).stdout.strip()

    def publish(self, *edits):
        for name, old, new in edits:
            text = (self.source / name).read_text()
            assert text.count(old) == 1, (name, old)
            (self.source / name).write_text(text.replace(old, new))
        run("git", "commit", "-qam", "next version", cwd=self.source, env=self.env)

    def update(self, *args):
        return run(self.target / "update.sh", "--yes", *args, env=self.env, ok=False)

    def survived(self, *messages):
        """Data, settings and files are as before, and the agent runs the installed version."""
        assert self.ask("SELECT content FROM messages ORDER BY id") == ["before the update", *messages]
        assert self.ask("SELECT content FROM memories") == ["The lamp is green"] and self.ask("SELECT name FROM projects") == ["Pier"]
        assert self.ask("SELECT title FROM conversations") == ["Harbour"] and self.ask("PRAGMA integrity_check") == ["ok"]
        assert "Beacon" in self.agent("config", "get", "agent.name")
        assert (self.data / "secrets/castellan.env").read_text() == SECRET and (self.data / "artifacts/chart.png").read_bytes() == b"picture"
        assert (self.data / "skills/tide/SKILL.md").exists()
        state = json.loads((self.data / "run/status.json").read_text())
        os.kill(state["pid"], 0)
        assert state["commit"] == self.head()


@pytest.fixture
def live(place, tmp_path):  # noqa: F811
    agent = Live(place, tmp_path)
    yield agent
    run("systemctl", "stop", env=agent.env, ok=False)


# A next version with another database layout. While it runs, a message arrives.
NEW_LAYOUT = ("castellan/db.py", '\n]\n\n\n', '\n    "ALTER TABLE messages ADD COLUMN mood TEXT NOT NULL DEFAULT \'\';",\n]\n\n\n')
ARRIVES = ("castellan/app.py", "        await self.start()\n        await self._stop.wait()\n", """        await self.start()
        if not self.db.one("SELECT 1 FROM messages WHERE content='arrived meanwhile'"):
            self.db.insert("messages", conversation_id="c1", role="user", content="arrived meanwhile", created=time.time())
        await self._stop.wait()
""")


def test_a_good_update_and_its_undoing_keep_everything(live):
    live.publish(NEW_LAYOUT, ARRIVES)
    done = live.update()
    out = done.stdout
    assert done.returncode == 0, out
    assert "Result: updated" in out and live.before[:7] in out and live.head()[:7] in out and live.head() != live.before
    assert "Read back and checked" in out and "artifacts/" in out and "secrets/" in out and "not-a-real-key" not in out
    path = next(ln.split("Backup:")[1].strip() for ln in out.splitlines() if "Backup:" in ln)
    with tarfile.open(path) as tar:
        assert "castellan.db" in tar.getnames() and not any(n.startswith("secrets") for n in tar.getnames())
    live.survived("arrived meanwhile")

    command = next(ln.split("Go back:")[1].strip() for ln in out.splitlines() if "Go back:" in ln)
    done = run("bash", "-c", command, env=live.env)  # exactly as printed
    assert "Result: undone" in done.stdout and "1 new messages" in done.stdout and live.head() == live.before, done.stdout
    time.sleep(1.5)
    live.survived("arrived meanwhile")
    assert live.ask("PRAGMA user_version") == [len(MIGRATIONS)]


def test_a_version_that_does_not_start_is_undone(live):
    live.publish(NEW_LAYOUT, ("castellan/app.py", "def serve(home: Path | None = None) -> int:\n", "def serve(home: Path | None = None) -> int:\n    raise SystemExit('no light')\n"))
    done = live.update()
    assert done.returncode == 1 and "the new version does not start" in done.stdout and "Result: NOT updated" in done.stdout, done.stdout
    assert live.head() == live.before and "is running again" in done.stdout
    time.sleep(1.5)
    live.survived()


def test_a_version_that_starts_but_cannot_chat_is_undone_without_losing_messages(live):
    """The chat breaks only once the new version has run, so the check before the start cannot see it."""
    marker = live.home / "started"
    live.publish(NEW_LAYOUT, (*ARRIVES[:2], ARRIVES[2].replace("        await self._stop.wait()\n", f"        Path({str(marker)!r}).touch()\n        await self._stop.wait()\n")),
                 ("castellan/orchestrator.py", "        return self.app.conversations.load(ident)\n",
                  f"        if __import__('pathlib').Path({str(marker)!r}).exists():\n            raise TypeError('can only concatenate list')\n        return self.app.conversations.load(ident)\n"))
    done = live.update()
    assert marker.exists() and done.returncode == 1 and "runs but failed its checks" in done.stdout, done.stdout
    assert "FAILED   Chat" in done.stdout and "can only concatenate list" in done.stdout and "1 new messages" in done.stdout
    assert live.head() == live.before
    time.sleep(1.5)
    live.survived("arrived meanwhile")
    assert list(live.data.glob("castellan.db.failed-update-*"))


def test_the_original_crash_is_found_before_the_new_version_starts(live):
    """A failing lookup only costs a reply its context, so the check has to notice that the context is missing."""
    live.publish(("castellan/conversations.py", '*(current or conv)["related"]]', '*([] + "[]")]'))
    done = live.update()
    assert done.returncode == 1 and "did not reach the model" in done.stdout and "cannot answer a test message" in done.stdout, done.stdout
    assert live.head() == live.before
    time.sleep(1.5)
    live.survived()


def test_nothing_changes_when_the_backup_cannot_be_read(live):
    live.publish(("castellan/__init__.py", "0.1.0", "0.1.1"))
    pid = json.loads((live.data / "run/status.json").read_text())["pid"]
    script = live.target / "scripts/castellan.sh"
    original = script.read_text()
    run("git", "update-index", "--assume-unchanged", "scripts/castellan.sh", cwd=live.target, env=live.env)
    script.write_text(original.replace("\n", '\nif [ "$1" = backup ]; then echo "error: the backup cannot be read back" >&2; exit 1; fi\n', 1))
    done = live.update()
    script.write_text(original)
    assert done.returncode == 1 and "Nothing was changed" in done.stdout and live.head() == live.before, done.stdout
    assert json.loads((live.data / "run/status.json").read_text())["pid"] == pid
    live.survived()


# The parts
async def test_a_damaged_backup_is_noticed(make_app):
    app = await make_app(start=False)
    archive = backup.create(app.cfg)
    assert "0 messages" in backup.verify(app.cfg, archive)
    whole = archive.read_bytes()
    archive.write_bytes(whole[:len(whole) // 2])
    with pytest.raises(ValueError, match="cannot be read back"):
        backup.verify(app.cfg, archive)


async def test_discord_must_be_connected_when_it_is_configured(make_app):
    app = await make_app(start=False)
    assert verify.discord(app.cfg)[1:] == (True, "not configured")
    app.configure({"access.owner_id": "123456789012345678", "discord.enabled": True}, "test")
    app.cfg.secrets.set("DISCORD_TOKEN", "x" * 60)
    status = app.cfg.dir("run") / "status.json"
    assert not verify.discord(app.cfg)[1]
    for connected in (False, True):
        status.write_text(json.dumps({"pid": os.getpid(), "commit": verify.commit(), "discord": "state", "discord_connected": connected}))
        assert verify.discord(app.cfg)[1] is connected
    assert verify.service(app.cfg)[1]
    status.write_text(json.dumps({"pid": os.getpid(), "commit": "0" * 40, "discord": "state", "discord_connected": True}))
    assert not verify.service(app.cfg)[1]


async def test_missing_rows_and_damage_are_noticed(make_app):
    app = await make_app(start=False)
    assert verify.database(app.cfg)[1]
    (app.cfg.dir("run") / "update.json").write_text(json.dumps({"counts": {"messages": 3}}))
    assert "messages: 3 before, 0 now" in verify.database(app.cfg)[2]
    app.db.close()
    app.cfg.db_path.write_bytes(b"not a database" * 100)
    assert not verify.database(app.cfg)[1]


def test_rows_lost_without_a_new_layout_come_back(tmp_path):
    """The old version could read this database, but the update deleted from it. What arrived since stays too."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("bootguard", ROOT / "scripts/bootguard.py")
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    live_db, copy = tmp_path / "live.db", tmp_path / "copy.db"
    for path, rows in ((copy, [(1, "a"), (2, "b")]), (live_db, [(3, "c")])):
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, content TEXT)")
        db.executemany("INSERT INTO messages VALUES (?, ?)", rows)
        db.commit()
        db.close()
    assert "1 new messages" in guard.restore_database(live_db, copy, {"messages": 2})
    db = sqlite3.connect(live_db)
    assert [r[0] for r in db.execute("SELECT content FROM messages ORDER BY id")] == ["a", "b", "c"]
    db.close()
