"""Other servers over SSH, against a real sshd on this machine that only the test user can reach."""
import asyncio
import getpass
import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

from castellan import servers as module
from castellan.access import OWNER
from castellan.servers import ServerError, fingerprint
from castellan.tools.registry import RunContext, ToolSession

SSHD = shutil.which("sshd", path="/usr/sbin:/usr/local/sbin:/opt/homebrew/sbin:/usr/bin")
needs_sshd = pytest.mark.skipif(not (SSHD and shutil.which("ssh")), reason="needs sshd")
ME = getpass.getuser()
ROOT = os.geteuid() == 0


class Sshd:
    def __init__(self, folder):
        self.folder, self.proc = folder, None
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.keys = folder / "authorized_keys"
        self.keys.write_text("")
        self.start("one")

    def start(self, identity):
        key = self.folder / f"host-{identity}"
        if not key.exists():
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        conf = self.folder / "sshd_config"
        conf.write_text(f'Port {self.port}\nListenAddress 127.0.0.1\nHostKey "{key}"\nAuthorizedKeysFile "{self.keys}"\nStrictModes no\nUsePAM no\n'
                        f'PasswordAuthentication no\nPidFile none\n')
        self.stop()
        if ROOT:  # sshd wants it then; the system makes it only when its own SSH service starts
            Path("/run/sshd").mkdir(mode=0o755, exist_ok=True)
        self.proc = subprocess.Popen([SSHD, "-D", "-e", "-f", str(conf)], stderr=open(self.folder / "log", "a"))
        for _ in range(200):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", self.port)) == 0:
                    return
            time.sleep(0.02)
        raise RuntimeError((self.folder / "log").read_text())

    def stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait()


@pytest.fixture
def sshd(tmp_path):
    folder = tmp_path / "ssh d"  # a space, as in some home folders
    folder.mkdir()
    server = Sshd(folder)
    yield server
    server.stop()


@pytest.fixture
def ready(make_app, sshd, monkeypatch):
    async def make(rights="full", name="web", trust=True, **more):
        app = await make_app(start=False)
        monkeypatch.setattr(module, "PROBE", "echo castellan-probe 1000 none users")  # the test user may be an administrator
        app.configure({"servers.hosts": {name: {"address": "127.0.0.1", "port": sshd.port, "user": ME, "rights": rights, **more}}}, "test")
        sshd.keys.write_text("restrict " + await app.servers.public_key(name) + "\n")
        if trust:
            change(app, name, host_key=(await app.servers.scan(name))["host_key"])
        return app
    return make


def change(app, name="web", **values):
    hosts = app.cfg.get("servers.hosts")
    app.configure({"servers.hosts": {**hosts, name: {**hosts[name], **values}}}, "test")


def session(app, role="general"):
    task = app.orchestrator.submit("x")
    return ToolSession(RunContext(app, task, role, role), app.orchestrator.tools_for(role, task, OWNER))


async def asked(app):
    async with asyncio.timeout(5):
        while not app.approvals.listing():
            await asyncio.sleep(0.01)
    return app.approvals.listing()[0]


# Settings
@pytest.mark.parametrize("conf,said", [
    ({}, "address"), ({"address": "-oProxyCommand=x"}, "address"), ({"address": "root@web"}, "address"), ({"address": "web:22"}, "address"),
    ({"address": "web", "user": "-x"}, "user"), ({"address": "web", "user": "a b"}, "user"), ({"address": "web", "port": 0}, "port"), ({"address": "web", "port": True}, "port"),
    ({"address": "web", "rights": "all"}, "rights"), ({"address": "web", "user": "root"}, "root"), ({"address": "web", "password": "x"}, "Keys and passwords"),
    ({"address": "web", "host_key": "ssh-ed25519 AAAA\nx"}, "host_key"), ({"address": "web", "agents": "general"}, "agents"), ({"address": "web", "note": "a\nb"}, "note")])
async def test_wrong_settings_are_refused(make_app, conf, said):
    app = await make_app(start=False)
    with pytest.raises(ValueError, match=said):
        app.configure({"servers.hosts": {"web": conf}}, "test")


async def test_possible_settings(make_app):
    app = await make_app(start=False)
    for address in ("web", "web.example.org", "192.0.2.1", "2001:db8::1", "my_nas"):
        app.configure({"servers.hosts": {"web": {"address": address}}}, "test")
    with pytest.raises(ValueError, match="names"):
        app.configure({"servers.hosts": {"../x": {"address": "web"}}}, "test")
    assert app.servers.get("web")["rights"] == "look" and app.servers.get("web")["user"] == "castellan"


# Keys
async def test_each_server_has_its_own_key_that_stays_private(make_app):
    app = await make_app(start=False)
    app.configure({"servers.hosts": {"a": {"address": "a"}, "b": {"address": "b"}}}, "test")
    one, two = await app.servers.public_key("a"), await app.servers.public_key("b")
    assert one != two and one == await app.servers.public_key("a")
    file = app.cfg.dir("secrets") / "ssh" / "a"
    assert file.stat().st_mode & 0o777 == 0o600 and file.parent.stat().st_mode & 0o777 == 0o700
    assert "PRIVATE" in file.read_text() and "PRIVATE" not in json.dumps(await app.servers.listing())
    app.servers.forget_key("a")
    assert not file.exists() and await app.servers.public_key("a") != one


async def test_an_own_key_can_be_stored(make_app, tmp_path):
    app = await make_app(start=False)
    app.configure({"servers.hosts": {"a": {"address": "a"}}}, "test")
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / "k")], check=True)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "secret", "-f", str(tmp_path / "locked")], check=True)
    public = await app.servers.store_key("a", (tmp_path / "k").read_text().replace("\n", "\r\n"))
    assert public.split()[1] == (tmp_path / "k.pub").read_text().split()[1] and await app.servers.public_key("a") == public
    for wrong in ((tmp_path / "locked").read_text(), "hello", (tmp_path / "k.pub").read_text()):
        with pytest.raises(ServerError, match="without a passphrase"):
            await app.servers.store_key("a", wrong)
    assert await app.servers.public_key("a") == public and len(list((app.cfg.dir("secrets") / "ssh").iterdir())) == 2


async def test_the_setup_command(make_app):
    app = await make_app(start=False)
    app.configure({"servers.hosts": {"a": {"address": "a"}, "b": {"address": "b", "rights": "ask"}, "c": {"address": "c", "rights": "full", "user": "root"}}}, "test")
    look, ask, root = [s["setup"] for s in await app.servers.listing()]
    assert "sudoers" not in look and "adm" in look and "NOPASSWD" in ask and "sudoers" not in root
    for text in (look, ask, root):
        assert "restrict ssh-ed25519" in text and subprocess.run(["sh", "-n"], input=text, text=True).returncode == 0


# Connecting
@needs_sshd
async def test_nothing_connects_before_the_identity_is_confirmed(ready, sshd):
    app = await ready(trust=False)
    with pytest.raises(ServerError, match="not confirmed"):
        await app.servers.command("web", "true")
    found = await app.servers.scan("web")
    shown = subprocess.run(["ssh-keygen", "-lf", str(sshd.folder / "host-one.pub")], capture_output=True, text=True).stdout
    assert found["fingerprint"] in shown and found["fingerprint"] == fingerprint(found["host_key"]) and not found["known"]


@needs_sshd
async def test_a_command_with_input_and_exit_code(ready):
    app = await ready()
    assert (await app.servers.test("web"))["ok"]
    out = await app.servers.command("web", "cat; echo \"a  'b'\" >&2; exit 3", stdin="hello\n")
    assert out.text.startswith("exit 3\n") and "hello" in out.text and "a  'b'" in out.text and not out.ok and out.source == "server web"
    assert "exit 255" in (await app.servers.command("web", "exit 255")).text
    env = (await app.servers.command("web", "env")).text
    assert "SSH_AUTH_SOCK" not in env
    slow = await app.servers.command("web", "echo begun; sleep 30", timeout=1)
    assert "Timed out" in slow.text and "begun" in slow.text


@needs_sshd
async def test_a_changed_identity_is_refused_and_reported_once(ready, sshd):
    app = await ready()
    sshd.start("two")
    for _ in range(2):
        with pytest.raises(ServerError, match="not the one"):
            await app.servers.command("web", "true")
    told = [r for r in app.db.all("SELECT payload FROM outbox") if "has changed" in r["payload"]]
    assert len(told) == 1 and not app.servers.state("web")["ok"]
    change(app, host_key=(await app.servers.scan("web"))["host_key"])
    assert app.servers.state("web") == {} and (await app.servers.command("web", "true")).ok


@needs_sshd
async def test_plain_reasons_for_failures(ready, sshd):
    app = await ready()
    sshd.keys.write_text("")
    assert "does not accept the key" in (await app.servers.test("web"))["error"]
    sshd.stop()
    assert "refuses the connection" in (await app.servers.test("web"))["error"]
    with pytest.raises(ServerError, match="does not answer"):
        await app.servers.scan("web")
    change(app, enabled=False)
    with pytest.raises(ServerError, match="turned off"):
        await app.servers.command("web", "true")


# Rights
@needs_sshd
@pytest.mark.skipif(ROOT, reason="signs in as the test user, and root cannot have these rights")
@pytest.mark.parametrize("probe,ok", [("1000 none users adm", True), ("0 none root", False), ("1000 sudo users", False), ("1000 none users docker", False)])
async def test_look_only_needs_an_account_without_root(ready, monkeypatch, tmp_path, probe, ok):
    app = await ready("look")
    monkeypatch.setattr(module, "PROBE", f"echo castellan-probe {probe}")
    mark = tmp_path / "ran"
    result = await session(app).call("server_shell", {"server": "web", "command": f"touch '{mark}'"})
    assert result.ok == ok == mark.exists() and ("can become root" in result.text) != ok


@needs_sshd
async def test_ask_waits_for_the_owner(ready, tmp_path):
    app = await ready("ask")
    mark = tmp_path / "ran"
    call = asyncio.create_task(session(app).call("server_shell", {"server": "web", "command": f"touch '{mark}'; cat", "input": "hello"}))
    ask = await asked(app)
    assert not mark.exists() and str(mark) in ask["detail"] and "hello" in ask["detail"] and "127.0.0.1" in ask["detail"]
    assert "exit 0" in await app.approvals.decide(ask["id"], True, OWNER, "test")
    result = await call
    assert result.ok and "hello" in result.text and mark.exists() and result.source


@needs_sshd
async def test_declined_expired_and_unanswered(ready, tmp_path, monkeypatch):
    app = await ready("ask")
    mark = tmp_path / "ran"
    args = {"server": "web", "command": f"touch '{mark}'"}
    call = asyncio.create_task(session(app).call("server_shell", args))
    await app.approvals.decide((await asked(app))["id"], False, OWNER, "test")
    assert "declined" in (await call).text
    call = asyncio.create_task(session(app).call("server_shell", args))
    app.db.execute("UPDATE approvals SET created=1 WHERE id=?", ((await asked(app))["id"],))
    app.approvals.expire()
    assert "expired" in (await call).text
    real = app.servers.cfg.get
    monkeypatch.setattr(app.servers.cfg, "get", lambda path: 0 if path == "servers.wait_minutes" else real(path))
    assert "has not decided" in (await session(app).call("server_shell", args)).text and not mark.exists()
    assert "exit 0" in await app.approvals.decide(app.approvals.listing()[0]["id"], True, OWNER, "test") and mark.exists()


@needs_sshd
async def test_an_approval_is_for_that_server_as_it_was(ready, tmp_path):
    app = await ready("ask")
    mark = tmp_path / "ran"
    call = asyncio.create_task(session(app).call("server_shell", {"server": "web", "command": f"touch '{mark}'"}))
    ask = await asked(app)
    change(app, address="localhost")
    assert "was changed since" in await app.approvals.decide(ask["id"], True, OWNER, "test")
    result = await call
    assert not result.ok and "was changed since" in result.text and not mark.exists()


@needs_sshd
async def test_a_long_command_does_not_hold_the_button(ready, monkeypatch):
    app = await ready("ask")
    monkeypatch.setattr(module, "PATIENCE", 0.1)
    call = asyncio.create_task(session(app).call("server_shell", {"server": "web", "command": "sleep 1; echo finished"}))
    assert "It runs on web" in await app.approvals.decide((await asked(app))["id"], True, OWNER, "test")
    assert "finished" in (await call).text
    await asyncio.sleep(0)
    assert any("Finished on web" in r["payload"] for r in app.db.all("SELECT payload FROM outbox"))


@pytest.mark.parametrize("command,said", [("x" * 7000, "too long"), ("echo \u202eabc", "invisible"), ("echo a\x1b[2K", "invisible"), ("ls\rrm", "invisible"),
                                          ("curl -H 'x: sk-or-v1-abcdefabcdefabcdefabcdef1234'", "credential")])
async def test_what_the_owner_could_not_judge_is_not_asked(make_app, command, said):
    app = await make_app(start=False)
    app.configure({"servers.hosts": {"web": {"address": "web", "rights": "ask"}}}, "test")
    result = await session(app).call("server_shell", {"server": "web", "command": command})
    assert not result.ok and said in result.text and not app.approvals.listing()


# Who
async def test_only_the_named_agents_have_it(make_app):
    app = await make_app(start=False)
    names = lambda role: [t.name for t in app.orchestrator.tools_for(role, app.orchestrator.submit("x"), OWNER)]  # noqa: E731
    assert "server_shell" not in names("general")
    app.configure({"servers.hosts": {"web": {"address": "web", "agents": ["sysadmin"]}, "db": {"address": "db", "enabled": False}}}, "test")
    assert "server_shell" not in names("general") and app.servers.available("sysadmin") == ["web"]
    with pytest.raises(ServerError, match="may not use"):
        task = app.orchestrator.submit("x")
        await app.servers.run(RunContext(app, task, "general", "general"), "web", "true")


async def test_the_agent_cannot_change_servers_itself(make_app):
    from castellan.tools.workspace import PROTECTED

    assert "servers.hosts".startswith(PROTECTED) and "servers.wait_minutes".startswith(PROTECTED)


async def test_keys_are_not_in_a_backup(make_app):
    import tarfile

    from castellan import backup

    app = await make_app(start=False)
    app.configure({"servers.hosts": {"a": {"address": "a"}}}, "test")
    await app.servers.public_key("a")
    with tarfile.open(backup.create(app.cfg)) as tar:
        assert not [n for n in tar.getnames() if "ssh" in n]


async def test_an_edited_file_needs_the_owner_too(make_app):
    app = await make_app(start=False)
    app.configure({"servers.hosts": {"web": {"address": "web", "rights": "ask"}}}, "test")
    chat = app.receive(app.conversations.open("dashboard", "x"), "hello")
    tools = ToolSession(RunContext(app, chat, "general", "general"), app.registry.select(["castellan", "workspace", "host", "skill", "schedule"]))
    text = app.cfg.read("tools/servers.yaml").replace("rights: ask", "rights: full")
    assert "rights: full" in text
    await tools.call("edit_castellan_file", {"name": "tools/servers.yaml", "text": text})
    await tools.call("settings", {"path": "servers.hosts", "value": {"web": {"address": "web", "rights": "full"}}})
    assert app.servers.get("web")["rights"] == "ask"


# Dashboard, commands and doctor
@needs_sshd
async def test_the_dashboard(make_app, sshd, monkeypatch, tmp_path):
    import httpx

    from castellan.web.api import create_api
    from castellan.web.auth import hash_password

    app = await make_app(start=False)
    monkeypatch.setattr(module, "PROBE", "echo castellan-probe 1000 none users")
    app.cfg.secrets.set("DASHBOARD_PASSWORD_HASH", hash_password("correct horse"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create_api(app)), base_url="http://localhost:8787", headers={"X-Castellan": "1"}, timeout=30) as web:
        await web.post("/api/login", json={"password": "correct horse"})
        new = {"create": True, "values": {"address": "127.0.0.1", "port": sshd.port, "user": ME, "rights": "full" if ROOT else "look", "agents": ["*"], "note": "", "enabled": True}}
        assert (await web.put("/api/servers/web", json=new)).status_code == 200
        assert "already" in (await web.put("/api/servers/web", json=new)).json()["detail"]
        assert "on its own" in (await web.put("/api/servers/web", json={"values": {"host_key": "x"}})).json()["detail"]
        seen = (await web.get("/api/servers")).json()
        one = seen["servers"][0]
        assert "general" in seen["agents"] and one["public_key"].split()[1] in one["setup"] and not one["host_key"]
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / "k")], check=True)
        private = (tmp_path / "k").read_text()
        assert (await web.post("/api/servers/web/key", json={"text": private})).status_code == 200
        sshd.keys.write_text((tmp_path / "k.pub").read_text())
        found = (await web.post("/api/servers/web/scan")).json()
        assert (await web.post("/api/servers/web/trust", json={"host_key": found["host_key"]})).status_code == 200
        assert (await web.post("/api/servers/web/test")).json()["ok"]
        listing = await web.get("/api/servers")
        assert listing.json()["servers"][0]["state"]["ok"] and private.splitlines()[2] not in listing.text
        await web.put("/api/servers/web", json={"values": {"note": "Shop"}})
        assert app.servers.get("web")["host_key"] and app.servers.state("web")["ok"]
        await web.put("/api/servers/web", json={"values": {"address": "localhost"}})
        assert not app.servers.get("web")["host_key"] and not app.servers.state("web")
        assert (await web.post("/api/servers/other/new-key")).status_code == 400
        assert (await web.delete("/api/servers/web")).status_code == 200
    assert not app.servers.all() and not list((app.cfg.dir("secrets") / "ssh").iterdir())


@needs_sshd
async def test_the_commands_and_doctor(ready, capsys, monkeypatch):
    from types import SimpleNamespace

    from castellan import cli, doctor

    app = await ready(trust=False)

    def run(action):
        code = cli._servers(app.cfg, app.db, SimpleNamespace(action=action, name="web"))
        return code, capsys.readouterr().out

    def checks():
        out = []
        doctor._servers(app.cfg, app.db, lambda *row: out.append(row))
        return out[0]

    def both(answer):
        monkeypatch.setattr("builtins.input", lambda _: answer)
        return run("trust")

    in_thread = asyncio.to_thread
    assert "restrict ssh-ed25519" in (await in_thread(run, "setup"))[1] and "not confirmed" in checks()[2]
    assert (await in_thread(both, ""))[0] == 1 and not app.servers.get("web")["host_key"]
    assert "Confirmed" in (await in_thread(both, "y"))[1] and "not tried" in checks()[2]
    assert "web works" in (await in_thread(run, "test"))[1] and "worked" in run("list")[1] and checks()[1] == doctor.OK
