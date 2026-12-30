import json
import sqlite3
import subprocess
from pathlib import Path

import pytest
import yaml

from castellan import backup, container, doctor, verify
from castellan.app import App
from castellan.config import Config
from castellan.db import MIGRATIONS, Database

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def inside(monkeypatch):
    monkeypatch.setenv("CASTELLAN_CONTAINER", "1")
    monkeypatch.setenv("CASTELLAN_COMMIT", "abc1234")


def older(home) -> Config:
    """An installation whose database has the schema before the newest one, with a message in it."""
    cfg = Config(home)
    cfg.ensure_dirs()
    db = backup.open_database(cfg)
    db.set_setting("keep", "me")
    db.conn.executescript(f"DROP TABLE mcp_tools; PRAGMA user_version={len(MIGRATIONS) - 1}")
    db.close()
    return cfg


def test_only_the_container_listens_on_every_address(home, monkeypatch):
    cfg = Config(home)
    assert container.dashboard_address(cfg) == ("127.0.0.1", 8787)
    monkeypatch.setenv("CASTELLAN_CONTAINER", "1")
    assert container.dashboard_address(cfg) == ("0.0.0.0", 8787)
    assert cfg.get("dashboard.host") == "127.0.0.1"  # so an exported configuration stays safe elsewhere


async def test_the_program_does_not_change_itself_in_a_container(inside, make_app):
    app = await make_app()
    app.db.set_setting("self_update.previous", "0" * 40)  # moved here from a normal installation
    for step in (app.selfdev.start(), app.selfdev.test("x"), app.selfdev.propose("x", "y"), app.selfdev.apply("t"), app.selfdev.rollback("t")):
        with pytest.raises(ValueError, match="pull a new image"):
            await step
    with pytest.raises(ValueError, match="pull a new image"):
        app.selfdev.prepare("a", "b")
    assert app.selfdev.status()["previous"] is None and verify.commit() == "abc1234"
    assert doctor._service()[0] == "ok" and "Docker" in doctor._service()[1]


def test_an_upgrade_is_preceded_by_a_backup(home):
    cfg = older(home)
    db = backup.open_database(cfg)
    assert db.scalar("PRAGMA user_version") == len(MIGRATIONS)
    db.close()
    saved = list(cfg.dir("backups").glob("before-upgrade-from-v*.tar.gz"))
    assert len(saved) == 1
    backup.open_database(cfg).close()
    backup.prune(cfg, 1)
    assert list(cfg.dir("backups").glob("before-upgrade-*")) == saved  # nothing to upgrade, no second one; and it is not tidied away
    backup.restore(cfg, saved[0])
    conn = sqlite3.connect(cfg.db_path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS) - 1
    conn.close()


def test_without_the_backup_nothing_is_upgraded(home, monkeypatch):
    cfg = older(home)

    def full(*args, **kwargs):
        raise OSError("no space left on device")

    monkeypatch.setattr(backup, "create", full)
    with pytest.raises(RuntimeError, match="nothing was changed: no space left"):
        App.create(home)
    db = Database(cfg.db_path)
    assert db.scalar("PRAGMA user_version") == len(MIGRATIONS) - 1 and db.setting("keep") == "me"
    db.close()


def test_a_new_installation_makes_no_backup(home):
    cfg = Config(home)
    cfg.ensure_dirs()
    backup.open_database(cfg).close()
    assert not list(cfg.dir("backups").iterdir())


def test_compose_files_have_safe_defaults():
    service = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]["castellan"]
    assert service["ports"] == ["127.0.0.1:8787:8787"] and service["restart"] == "unless-stopped" and service["stop_grace_period"] == "60s"
    for file in ("compose.yaml", "compose.browser.yaml"):
        text = json.dumps(yaml.safe_load((ROOT / file).read_text()))
        assert not [w for w in ("docker.sock", "privileged\": true", "network_mode", "pid\"") if w in text]


def test_the_image_gets_only_what_it_needs():
    lines = [ln for ln in (ROOT / ".dockerignore").read_text().splitlines() if ln and not ln.startswith("#")]
    assert lines[0] == "*" and {ln[1:] for ln in lines if ln.startswith("!")} == {"castellan", "docker/castellan", "docker/needs.py", "pyproject.toml", "README.md", "LICENSE"}
    done = subprocess.run(["python3", ROOT / "docker/needs.py", "x"], capture_output=True, text=True)
    assert done.returncode  # it lies next to pyproject.toml only while the image is built
