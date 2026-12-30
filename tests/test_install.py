"""Installer, wrapper, service definitions, update with rollback, uninstall. Nothing here touches the real service or home folder."""
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from castellan import service
from tests.conftest import stand_ins

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = [ROOT / n for n in ("get.sh", "install.sh", "uninstall.sh", "update.sh", "scripts/run.sh", "scripts/castellan.sh", "scripts/env.sh")]


def contained(env) -> bool:
    """Whether the installer, started with this environment, can only find stand-ins and a temporary unit file."""
    first = Path((env or {}).get("PATH", "").split(":")[0])
    unit = (env or {}).get("CASTELLAN_UNIT", "")
    return bool(unit) and not unit.startswith("/etc/") and all((first / name).is_file() and str(first) not in ("/bin", "/usr/bin") for name in ("systemctl", "sudo"))


def run(*cmd, cwd=None, env=None, ok=True, stdin=subprocess.DEVNULL):
    if any(n in str(c) for c in cmd for n in ("install.sh", "update.sh", "get.sh")) and cmd[0] != "shellcheck" and "-n" not in cmd:
        assert contained(env), "this would reach the real service: use the environment of the `place` fixture"
    done = subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
    assert not ok or done.returncode == 0, done.stdout
    return done


@pytest.fixture
def place(tmp_path):
    """A published repository, an installation cloned from it (in a folder with a space) and an empty home.

    The unit file is a temporary one and programs that control services are stand-ins. An unexpected call fails the test."""
    calls = tmp_path / "service-calls"
    tools = stand_ins(tmp_path / "stand-ins", calls)
    source, target, home = tmp_path / "published", tmp_path / "my agent", tmp_path / "home"
    home.mkdir()
    env = {"PATH": f"{tools}:{os.environ['PATH']}", "CASTELLAN_UNIT": str(tmp_path / "castellan.service"), "HOME": str(home), "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@localhost",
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
    yield target, home, env, publish
    assert not calls.exists(), f"unexpected service control:\n{calls.read_text()}"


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
    done = run(target / "uninstall.sh", "--yes", env=env)
    assert "were kept" in done.stdout and not (target / ".venv").exists() and not link.exists()
    assert (home / ".local/share/castellan/castellan.db").is_file() and (home / ".config/castellan/agent/personality.md").is_file()


# Services
def as_linux(env, tmp_path, systemctl="exit 0"):
    """Play Linux with an installed service, whose control is only written down."""
    calls = tmp_path / "service-calls"
    for name, text in {"uname": "echo Linux", "systemctl": f'echo "$*" >> "{calls}"; {systemctl}'}.items():
        (tmp_path / "stand-ins" / name).write_text(f"#!/bin/sh\n{text}\n")
        (tmp_path / "stand-ins" / name).chmod(0o755)

    def seen():
        lines = calls.read_text().splitlines() if calls.exists() else []
        calls.unlink(missing_ok=True)
        return lines
    return Path(env["CASTELLAN_UNIT"]), seen


@pytest.mark.parametrize("script", ["install.sh", "update.sh", "uninstall.sh", "get.sh"])
def test_the_real_service_is_out_of_reach_of_the_tests(place, script):
    target, home, env, _ = place
    for unsafe in (None, {**env, "CASTELLAN_UNIT": ""}, {**env, "CASTELLAN_UNIT": "/etc/systemd/system/castellan.service"}, {**env, "PATH": "/usr/bin:/bin"}):
        with pytest.raises(AssertionError, match="would reach the real service"):
            run(target / script, "--help", env=unsafe)
    assert contained(env) and shutil.which("systemctl", path=env["PATH"]).startswith(str(home.parent))


def test_uninstall_removes_its_own_service(place, tmp_path):
    target, _, env, _ = place
    unit, seen = as_linux(env, tmp_path)
    unit.write_text(service.systemd(target))
    run(target / "uninstall.sh", "--yes", env=env)
    assert seen() == ["stop castellan", "disable -q castellan", "daemon-reload"] and not unit.exists()


def test_a_second_copy_leaves_the_service_of_the_first_alone(place, tmp_path):
    target, home, env, publish = place
    unit, seen = as_linux(env, tmp_path)
    live = tmp_path / "live 100%"
    live.mkdir()
    unit.write_text(service.systemd(live))
    publish(".env.example", "new text\n")
    before = run("git", "rev-parse", "HEAD", cwd=target, env=env).stdout
    for command in (["update.sh"], ["update.sh", "--rollback"], ["uninstall.sh"], ["install.sh", "--no-claude", "--no-browser"]):
        done = run(target / command[0], *command[1:], "--yes", env=env, ok=False)
        assert done.returncode == 1 and f"belongs to the copy in {live}, not to this one" in done.stdout and "Nothing was changed" in done.stdout, done.stdout
    assert seen() == [] and unit.exists() and (target / ".venv").exists() and list(home.iterdir()) == []
    assert run("git", "rev-parse", "HEAD", cwd=target, env=env).stdout == before

    live.rmdir()  # a copy that was moved or deleted does not block the one that replaces it
    run(target / "uninstall.sh", "--yes", env=env)
    assert "stop castellan" in seen() and not unit.exists()


def test_the_same_folder_through_a_link_is_not_a_second_copy(place, tmp_path):
    target, _, env, _ = place
    unit, seen = as_linux(env, tmp_path)
    unit.write_text(service.systemd(target))
    (tmp_path / "link").symlink_to(target)
    run(tmp_path / "link/uninstall.sh", "--yes", env=env)
    assert "stop castellan" in seen()


@pytest.mark.skipif(sys.platform != "darwin", reason="reads a launchd file with a macOS program")
def test_a_second_copy_on_macos_leaves_the_service_alone(place, tmp_path):
    target, home, env, _ = place
    plist = home / "Library/LaunchAgents/com.castellan.agent.plist"
    plist.parent.mkdir(parents=True)
    (tmp_path / "live & well").mkdir()
    plist.write_text(service.launchd(tmp_path / "live & well"))
    done = run(target / "uninstall.sh", "--yes", env=env, ok=False)
    assert done.returncode == 1 and "belongs to the copy in" in done.stdout and "live & well" in done.stdout and plist.exists()
