"""Installer, wrapper, service definitions, update with rollback, uninstall. Nothing here touches the real service or home folder."""
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from castellan import service

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = [ROOT / n for n in ("get.sh", "install.sh", "uninstall.sh", "update.sh", "scripts/run.sh", "scripts/castellan.sh", "scripts/env.sh")]


def run(*cmd, cwd=None, env=None, ok=True, stdin=subprocess.DEVNULL):
    done = subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
    assert not ok or done.returncode == 0, done.stdout
    return done


@pytest.fixture
def place(tmp_path):
    """A published repository, an installation cloned from it (in a folder with a space) and an empty home."""
    source, target, home = tmp_path / "published", tmp_path / "my agent", tmp_path / "home"
    home.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@localhost",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@localhost"}
    names = run("git", "ls-files", "-co", "--exclude-standard", cwd=ROOT).stdout.splitlines()
    for name in names:
        if not name.startswith(("dashboard/", "castellan/web/static/")) and (ROOT / name).is_file():
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, source / name)
    run("git", "init", "-q", "-b", "main", cwd=source, env=env)
    run("git", "add", "-A", cwd=source, env=env)
    run("git", "commit", "-qm", "first", cwd=source, env=env)
    run("git", "clone", "-q", source, target, env=env)
    (target / ".venv/bin").mkdir(parents=True)
    python = target / ".venv/bin/python"
    python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')  # the tests' own packages; nothing is downloaded
    python.chmod(0o755)

    def publish(name, text, message="change"):
        (source / name).write_text(text)
        run("git", "commit", "-qam", message, cwd=source, env=env)
    return target, home, env, publish


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_scripts_are_valid(script):
    run("bash", "-n", script)
    if shutil.which("shellcheck"):
        run("shellcheck", "-x", script, cwd=ROOT)


def test_root_runs_the_system_command_not_a_function_of_the_same_name():
    """As root there is no sudo in between. The script once called itself this way, without end."""
    line = next(ln for ln in (ROOT / "install.sh").read_text().splitlines() if ln.startswith("as_root()"))
    done = run("bash", "-c", f"id() {{ printf 0; }}; have() {{ :; }}; echo() {{ printf LOOP; }}; {line}\nas_root echo fine")
    assert done.stdout == "fine\n"


def test_a_refused_password_is_asked_three_times_and_ctrl_c_leaves():
    text = (ROOT / "install.sh").read_text()
    function = text[text.index("setup_password() {"):text.index("install_castellan() {")]
    for code, tries in ((1, 3), (130, 1), (0, 1)):
        done = run("bash", "-c", f"set -euo pipefail; note() {{ :; }}; castellan() {{ printf x; return {code}; }}; {function}\nsetup_password; printf ' done'", ok=False)
        assert done.stdout == "x" * tries + ("" if code == 130 else " done")


def test_service_files_quote_awkward_paths():
    root = Path('/srv/50% off & "more" $HOME')
    unit = service.systemd(root, "ann", "/home/ann")
    assert 'ExecStart=/bin/bash "/srv/50%% off & \\"more\\" $$HOME/scripts/run.sh"' in unit and "User=ann" in unit and "Restart=always" in unit
    plist = plistlib.loads(service.launchd(root, "/Users/ann", "/logs").encode())
    assert plist["ProgramArguments"][1] == f"{root}/scripts/run.sh" and plist["KeepAlive"] and plist["StandardOutPath"] == "/logs/service.log"


def test_the_service_uses_the_folders_of_the_installing_shell(monkeypatch):
    for name in service.FOLDERS:
        monkeypatch.delenv(name, raising=False)
    assert "XDG_" not in service.systemd()
    monkeypatch.setenv("XDG_CONFIG_HOME", "/my conf")
    assert '"XDG_CONFIG_HOME=/my conf"' in service.systemd()
    assert plistlib.loads(service.launchd().encode())["EnvironmentVariables"]["XDG_CONFIG_HOME"] == "/my conf"


def test_the_command_runs_its_own_code_in_any_folder(place, tmp_path):
    target, home, env, _ = place
    (tmp_path / "other/castellan").mkdir(parents=True)
    for name in ("__init__.py", "__main__.py"):
        (tmp_path / "other/castellan" / name).write_text("raise SystemExit('the wrong copy')\n")
    unit = run(target / "scripts/castellan.sh", "service-file", "systemd", cwd=tmp_path / "other", env=env).stdout
    assert f"{target}/scripts/run.sh" in unit


def test_check_reports_and_changes_nothing(place):
    target, home, env, _ = place
    shutil.rmtree(target / ".venv")
    done = run(target / "install.sh", "--check", env=env, ok=False)
    assert done.returncode == 1 and "not installed yet" in done.stdout
    assert list(home.iterdir()) == [] and not (target / ".venv").exists()
    assert run(target / "install.sh", "--nonsense", env=env, ok=False).returncode == 2


def test_folders_can_be_moved_with_the_env_file(place, tmp_path):
    target, home, env, _ = place
    (target / ".env").write_text(f'# comment\nCASTELLAN_HOME="{tmp_path}/all in one"\nANTHROPIC_API_KEY=ignored\n')
    out = run(target / "scripts/castellan.sh", "init", env=env, cwd=tmp_path).stdout
    assert f"{tmp_path}/all in one/data" in out and (tmp_path / "all in one/config/agent/personality.md").is_file()
    assert not (home / ".local").exists()


def test_update_keeps_everything_and_undoes_a_broken_version(place):
    target, home, env, publish = place
    agent = target / "scripts/castellan.sh"
    run(agent, "init", env=env)
    personality = home / ".config/castellan/agent/personality.md"
    personality.write_text("Speak like a lighthouse keeper.\n")
    run(agent, "config", "set", "agent.name", "Beacon", env=env)

    def head():
        return run("git", "rev-parse", "HEAD", cwd=target, env=env).stdout.strip()

    def kept():
        assert personality.read_text() == "Speak like a lighthouse keeper.\n"
        assert '"Beacon"' in run(agent, "config", "get", "agent.name", env=env).stdout

    assert "up to date" in run(target / "update.sh", "--yes", env=env).stdout
    publish("README.md" if (target / "README.md").exists() else ".env.example", "new text\n", "harmless change")
    before = head()
    done = run(target / "update.sh", "--yes", env=env)
    assert "harmless change" in done.stdout and "Result: updated" in done.stdout and head() != before
    assert len(list((home / ".local/share/castellan/backups").glob("*.tar.gz"))) == 1
    kept()

    good = head()
    publish("castellan/config.py", "raise SystemExit('broken release')\n", "broken")
    done = run(target / "update.sh", "--yes", env=env, ok=False)
    assert done.returncode == 1 and "was undone" in done.stdout and "cannot answer a test message" in done.stdout and head() == good, done.stdout
    kept()

    (target / "pyproject.toml").write_text("changed by hand")
    assert "uncommitted changes" in run(target / "update.sh", "--yes", env=env, ok=False).stdout


def test_uninstall_keeps_data_and_never_purges_unasked(place):
    target, home, env, _ = place
    run(target / "scripts/castellan.sh", "init", env=env)
    link = home / ".local/bin/castellan"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target / "scripts/castellan.sh")
    assert "init" in run(link, "--help", env=env).stdout  # the command works through the link
    done = run(target / "uninstall.sh", "--yes", "--purge", env=env, ok=False)
    assert done.returncode == 1 and "Nothing was removed" in done.stdout and (target / ".venv").exists()
    if sys.platform == "linux" and Path("/etc/systemd/system/castellan.service").exists():
        pytest.skip("a real service is installed here")
    done = run(target / "uninstall.sh", "--yes", env=env)
    assert "were kept" in done.stdout and not (target / ".venv").exists() and not link.exists()
    assert (home / ".local/share/castellan/castellan.db").is_file() and (home / ".config/castellan/agent/personality.md").is_file()
