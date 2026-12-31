"""Other servers over SSH. Each has its own key, a confirmed identity, and rights:

  look   an account there without a way to become root. The other server enforces it; Castellan checks that it is so
  ask    every command waits for the owner. Castellan enforces it
  full   commands run at once

Keys are files under secrets/ssh, never part of the configuration, a backup or an answer of the API."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import unicodedata
from pathlib import Path

from . import log
from .schema import SERVER
from .tools.host import run_shell
from .tools.registry import Registry, ToolResult, params

logger = log.get("servers")
TOOLS = ("list_servers", "server_shell")
STATE = "servers.state"
RECHECK = 86400
PATIENCE = 20  # seconds the approval button waits for the result
SHOWN = 6000  # characters of a command in a request
MISSING = "the SSH programs are not installed on this machine (package openssh-client)"
ROOT_GROUPS = {"root", "docker", "lxd", "incus-admin", "disk"}  # membership is as good as root
PROBE = "sh -c 'echo \"castellan-probe $(id -u) $(if sudo -n true 2>/dev/null; then echo sudo; else echo none; fi) $(id -Gn)\"'"


class ServerError(ValueError):
    pass


def settings(conf: dict) -> dict:
    return {k: conf.get(k, d) for k, (d, _) in SERVER.items()}


def fingerprint(key: str) -> str:
    """As ssh shows it."""
    return "SHA256:" + base64.b64encode(hashlib.sha256(base64.b64decode(key.split()[1])).digest()).decode().rstrip("=") if key else ""


class Servers:
    def __init__(self, cfg, db, approvals=None, notify=None):
        self.cfg, self.db, self.approvals, self.notify = cfg, db, approvals, notify
        self._runs: dict[str, asyncio.Task] = {}  # approved commands, for the agent that waits
        if approvals:
            approvals.on("server_command", self._approved)

    def all(self) -> dict[str, dict]:
        return {name: settings(conf) for name, conf in self.cfg.get("servers.hosts").items()}

    def get(self, name: str) -> dict:
        servers = self.all()
        if name not in servers:
            raise ServerError(f"there is no server {name}. Configured: {', '.join(servers) or 'none'}")
        return servers[name]

    def available(self, role: str) -> list[str]:
        """Servers this agent may use."""
        return [n for n, c in self.all().items() if c["enabled"] and ("*" in c["agents"] or role in c["agents"])]

    def changed(self, name: str, values: dict | None) -> dict:
        """The change of configuration that sets `values` for one server, or removes it (None)."""
        hosts = {k: dict(v) for k, v in self.cfg.get("servers.hosts").items()}
        if values is None:
            self.get(name)
            del hosts[name]
        else:
            before = settings(hosts.get(name, {}))
            new = {**before, **values}
            if (new["address"], new["port"]) != (before["address"], before["port"]):
                new["host_key"] = ""
            hosts[name] = {k: v for k, v in new.items() if k == "address" or v != SERVER.get(k, (None,))[0]}
        return {"servers.hosts": hosts}

    # Keys
    def _key(self, name: str) -> Path:
        folder = self.cfg.dir("secrets") / "ssh"
        folder.mkdir(mode=0o700, exist_ok=True)
        return folder / name

    async def public_key(self, name: str) -> str:
        """The key to allow on the other server. Made on first use."""
        self.get(name)
        file = self._key(name)
        if not file.exists():
            await self._program("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"castellan-{name}", "-f", str(file))
        return file.with_suffix(".pub").read_text().strip()

    async def store_key(self, name: str, text: str) -> str:
        """Use a key the owner already has. Returns its public part."""
        self.get(name)
        file = self._key(name)
        descriptor, part = tempfile.mkstemp(dir=file.parent, prefix=".new-")  # mode 0600
        try:
            with os.fdopen(descriptor, "w") as out:
                out.write(text.replace("\r\n", "\n").strip() + "\n")
            try:
                public = (await self._program("ssh-keygen", "-y", "-P", "", "-f", part)).strip()
            except ServerError as exc:
                raise ServerError(MISSING if str(exc) == MISSING else "this is not a private key that works without a passphrase") from None
            file.with_suffix(".pub").write_text(public + "\n")
            os.replace(part, file)
        finally:
            Path(part).unlink(missing_ok=True)
        self._remember(name, None)
        return public

    def forget_key(self, name: str) -> None:
        self._key(name).unlink(missing_ok=True)
        self._key(name).with_suffix(".pub").unlink(missing_ok=True)
        self._remember(name, None)

    async def _program(self, *argv: str, timeout: float = 20) -> str:
        if not shutil.which(argv[0]):
            raise ServerError(MISSING)
        code, out = await run_shell(list(argv), self.cfg.home, timeout)
        if code:
            raise ServerError(out.strip()[-300:] or f"{argv[0]} failed")
        return out if code == 0 else ""

    # Identity
    async def scan(self, name: str) -> dict:
        """Ask the server for its identity. The owner compares the fingerprint and confirms it."""
        conf = self.get(name)
        if not shutil.which("ssh-keyscan"):
            raise ServerError(MISSING)
        _, out = await run_shell(["ssh-keyscan", "-T", "8", "-p", str(conf["port"]), "-t", "ed25519,ecdsa,rsa", conf["address"]], self.cfg.home, 30)
        keys = [m[1] for line in out.splitlines() if not line.startswith("#") and (m := re.match(r"\S+ ((?:ssh|ecdsa)-\S+ [A-Za-z0-9+/=]+)$", line.strip()))]
        if not keys:
            raise ServerError(f"{conf['address']} does not answer on port {conf['port']}")
        order = ("ssh-ed25519", "ecdsa", "ssh-rsa")
        best = min(keys, key=lambda k: next((i for i, start in enumerate(order) if k.startswith(start)), 9))
        return {"host_key": best, "fingerprint": fingerprint(best), "type": best.split()[0], "known": bool(conf["host_key"]), "same": conf["host_key"] == best}

    def setup(self, name: str, public: str) -> str:
        """What the owner runs on the other server: makes the account if there is none, and allows the key."""
        conf = self.get(name)
        user, root = conf["user"], conf["user"] == "root"
        extra = ('  for g in adm systemd-journal; do usermod -aG "$g" "$u" 2>/dev/null || true; done  # may read logs\n' if conf["rights"] == "look" else
                 "" if root else f"  echo \"$u ALL=(ALL) NOPASSWD: ALL\" > /etc/sudoers.d/castellan-{name} && chmod 440 /etc/sudoers.d/castellan-{name}\n")
        need = "" if conf["rights"] == "look" or root else "  [ -d /etc/sudoers.d ] || { echo 'Install sudo here first.'; exit 1; }\n"
        return (f"$(command -v sudo) sh -s <<'CASTELLAN'\nset -e\nu='{user}'\nif ! id \"$u\" >/dev/null 2>&1; then\n" + need +
                "  useradd -m -s \"$(command -v bash || echo /bin/sh)\" \"$u\"\n  usermod -p '*' \"$u\"  # no password, key only\n" + extra +
                "fi\nh=$(eval echo \"~$u\")\nmkdir -p \"$h/.ssh\"\ntouch \"$h/.ssh/authorized_keys\"\n"
                f"grep -qF '{public.split()[1]}' \"$h/.ssh/authorized_keys\" || echo 'restrict {public}' >> \"$h/.ssh/authorized_keys\"\n"
                "chown -R \"$u:\" \"$h/.ssh\"\nchmod 700 \"$h/.ssh\"\nchmod 600 \"$h/.ssh/authorized_keys\"\necho 'Castellan may sign in now.'\nCASTELLAN")

    # Connecting
    async def _ssh(self, name: str, conf: dict, command: str, timeout: float, stdin: bytes = b"") -> tuple[int | None, str]:
        """Run one command there. Raises ServerError if the connection did not come about."""
        if not conf["enabled"]:
            raise ServerError(f"{name} is turned off")
        if not conf["host_key"]:
            raise ServerError(f"the identity of {name} is not confirmed yet. The owner does that in the dashboard under Servers, or with castellan servers trust {name}")
        if not shutil.which("ssh"):
            raise ServerError(MISSING)
        await self.public_key(name)
        known = self.cfg.dir("run") / f"known-host-{name}"
        known.write_text(f"castellan-{name} {conf['host_key']}\n")
        options = {"BatchMode": "yes", "IdentitiesOnly": "yes", "IdentityAgent": "none", "StrictHostKeyChecking": "yes", "HostKeyAlias": f"castellan-{name}",
                   "GlobalKnownHostsFile": "/dev/null", "UpdateHostKeys": "no", "PreferredAuthentications": "publickey", "ForwardAgent": "no", "ForwardX11": "no",
                   "ClearAllForwardings": "yes", "ConnectTimeout": "10", "ServerAliveInterval": "15", "ServerAliveCountMax": "4", "LogLevel": "ERROR",
                   "UserKnownHostsFile": f'"{known}"'}
        argv = ["ssh", "-F", "/dev/null", "-T", "-i", str(self._key(name)), "-p", str(conf["port"]), "-l", conf["user"]]
        argv += [part for key, value in options.items() for part in ("-o", f"{key}={value}")]
        code, out = await run_shell([*argv, "--", conf["address"], command], self.cfg.home, timeout, stdin=stdin)
        if code == 255:  # ssh itself failed, or the command ended with 255, which ssh does not tell apart
            problem = self._why(name, conf, out)
            if problem:
                self._remember(name, conf, problem)
                raise ServerError(problem)
        return code, out

    def _why(self, name: str, conf: dict, out: str) -> str:
        text = out.strip()[-600:]
        if "Host key verification failed" in text or "HOST IDENTIFICATION HAS CHANGED" in text or "host key type found" in text:
            if self.notify and "identity" not in self.state(name).get("error", ""):
                self.notify(f"{conf['address']} shows another identity than the one you confirmed. Either the server was set up anew, or something else answers in its "
                            "place. I do not connect to it. If you know the reason, confirm the new identity in the dashboard under Servers.",
                            title=f"The identity of {name} has changed", severity="high")
            return f"the identity of {name} is not the one the owner confirmed, so there is no connection"
        if "Permission denied" in text and "publickey" in text:
            return f"{name} does not accept the key for {conf['user']}. Run the setup command there"
        for words, said in (("Could not resolve", "its address is not known"), ("Connection refused", "it refuses the connection"), ("timed out", "it does not answer"),
                            ("No route to host", "it cannot be reached"), ("Network is unreachable", "it cannot be reached"), ("Connection closed by", "it closed the connection"),
                            ("Connection reset by", "it closed the connection"), ("Too many authentication", "it refused to sign in")):
            if re.search(rf"^(ssh: |kex_|{re.escape('Connection ')}|client_loop|Received disconnect|Timeout).*", text, re.M) and words in text:
                return f"{name}: {said}"
        return ""

    async def test(self, name: str) -> dict:
        """Connect, and look what the account may do there."""
        conf = self.get(name)
        try:
            code, out = await self._ssh(name, conf, PROBE, 40)
            found = re.search(r"^castellan-probe (\d+) (\w+) ?(.*)$", out, re.M)
            if not found:
                raise ServerError(f"{name} answered something unexpected: {out.strip()[:200] or 'nothing'}")
            root = found[1] == "0" or found[2] == "sudo" or bool(ROOT_GROUPS & set(found[3].split()))
            if conf["rights"] == "look" and root:
                raise ServerError(f"{conf['user']} can become root on {name}, so \"look only\" would be an empty promise. Use an account without sudo, or choose other rights")
            self._remember(name, conf, "", root)
        except ServerError as exc:
            self._remember(name, conf, str(exc))
        return self.state(name)

    # What is known about each
    def _mark(self, conf: dict) -> str:
        return hashlib.sha256(json.dumps([conf[k] for k in ("address", "port", "user", "host_key", "rights")]).encode()).hexdigest()

    def _remember(self, name: str, conf: dict | None, error: str = "", root: bool | None = None) -> None:
        states = self.db.setting(STATE) or {}
        states.pop(name, None)
        if conf:
            states[name] = {"mark": self._mark(conf), "ok": not error, "error": error, "root": root, "checked": time.time()}
        self.db.set_setting(STATE, states)

    def state(self, name: str) -> dict:
        """{} if the server was not tried since its settings changed."""
        known = (self.db.setting(STATE) or {}).get(name, {})
        return known if known and known["mark"] == self._mark(self.get(name)) else {}

    async def listing(self) -> list[dict]:
        out = []
        for name, conf in self.all().items():
            try:
                public = await self.public_key(name)
                more = {"public_key": public, "setup": self.setup(name, public), "problem": ""}
            except (ServerError, OSError) as exc:
                more = {"public_key": "", "setup": "", "problem": str(exc)}
            out.append({"name": name, **conf, **more, "fingerprint": fingerprint(conf["host_key"]), "state": self.state(name)})
        return out

    # Commands
    async def command(self, name: str, command: str, stdin: str = "", timeout: float = 0) -> ToolResult:
        """Run it, whatever the rights are; `run` decides about those."""
        conf, timeout = self.get(name), timeout or self.cfg.get("tools.shell_timeout_s")
        if conf["rights"] == "look":
            state = self.state(name)
            if not state.get("ok") or time.time() - state["checked"] > RECHECK:
                state = await self.test(name)
            if not state.get("ok"):
                raise ServerError(state["error"])
        code, out = await self._ssh(name, conf, command, min(max(timeout, 1), 14400), stdin.encode())
        if code is None:
            return ToolResult(f"Timed out after {timeout:.0f}s. The connection was closed; the command may still be running there.\n{out}", ok=False, source=f"server {name}")
        return ToolResult(f"exit {code}\n{out}", ok=code == 0, source=f"server {name}")

    async def run(self, ctx, name: str, command: str, stdin: str = "", timeout: float = 0) -> ToolResult:
        if name not in self.available(ctx.role):
            raise ServerError(f"{ctx.role} may not use a server {name}. Available: {', '.join(self.available(ctx.role)) or 'none'}")
        conf = self.get(name)
        if conf["rights"] != "ask":
            self.db.audit(f"agent:{ctx.agent}", "server.command", f"[{ctx.task_id}] {name}: {command}")
            return await self.command(name, command, stdin, timeout)
        shown = f"{command}\n\nInput:\n{stdin}" if stdin else command
        if len(shown) > SHOWN:
            raise ServerError(f"the owner has to read this before it runs, and it is too long for that. Use at most {SHOWN} characters")
        if odd := next((c for c in shown if c not in "\n\t" and unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp", "Co", "Cn")), ""):
            raise ServerError(f"this contains the invisible character U+{ord(odd):04X}, so the owner could not see what runs")
        if log.redact(shown) != shown:
            raise ServerError("this contains something that looks like a credential, which would be shown in a chat")
        payload = {"server": name, "to": self._mark(conf), "command": command, "stdin": stdin, "timeout": timeout}
        text = shown.replace("```", "'''")
        changed = " (''' stands for three backticks)" if text != shown else ""
        asked = self.approvals.request("server_command", f"Run on {name}", f"{ctx.role} wants to run this as {conf['user']} on {name} ({conf['address']}){changed}:\n\n```\n{text}\n```",
                                       payload, f"agent:{ctx.agent}", ctx.task)
        return await self._decision(asked["id"], payload)

    async def _decision(self, ident: str, payload: dict) -> ToolResult:
        minutes = self.cfg.get("servers.wait_minutes")
        until = time.time() + minutes * 60
        while True:
            row = self.approvals.get(ident)
            if row["state"] == "declined":
                return ToolResult("The owner declined this command. Do not try to reach the same in another way; say what you wanted to do and why.", ok=False)
            if row["state"] == "expired":
                return ToolResult("The request expired without an answer. The command did not run.", ok=False)
            if run := self._runs.pop(json.dumps(payload), None):
                return await asyncio.shield(run)
            if row["outcome"]:
                return ToolResult(row["outcome"], ok=False)
            if row["state"] == "pending" and time.time() > until:
                return ToolResult(f"The owner has not decided within {minutes} minutes, so the command has not run. Request {ident} stays open. If it is approved later, it runs then "
                                  "and the owner sees the result. Finish what you can without it and say what is missing.", ok=False)
            await asyncio.sleep(0.3)

    async def _approved(self, payload: dict, actor: str) -> str:
        name = payload["server"]
        if self._mark(self.get(name)) != payload["to"]:
            raise ServerError(f"{name} was changed since this was asked, so nothing was run")
        self.db.audit(actor, "server.command", f"{name}: {payload['command']}")

        async def carry_out() -> ToolResult:
            try:
                return await self.command(name, payload["command"], payload["stdin"], payload["timeout"])
            except (ServerError, OSError) as exc:
                return ToolResult(f"It was approved, but did not run: {exc}", ok=False)

        def short(result: ToolResult) -> str:
            return result.text if len(result.text) < 800 else f"{result.text[:300]}\n[...]\n{result.text[-450:]}"

        run = asyncio.create_task(carry_out())
        while len(self._runs) > 20:  # nobody waited for these
            self._runs.pop(next(iter(self._runs)))
        self._runs[json.dumps(payload)] = run
        done, _ = await asyncio.wait({run}, timeout=PATIENCE)
        if done:
            return f"{name}: {short(run.result())}"
        run.add_done_callback(lambda r: None if r.cancelled() else self.notify(short(r.result()), title=f"Finished on {name}"))
        return f"It runs on {name}. You get a message when it is finished."


def register(reg: Registry) -> None:
    @reg.tool("list_servers", "host", "The other servers you may use over SSH, with their rights and whether they can be reached.", params(), owner_only=True)
    async def list_servers(ctx):
        app, out = ctx.app, []
        said = {"look": "look only: an account without root", "ask": "every command waits for the owner's approval", "full": "commands run at once"}
        for name in app.servers.available(ctx.role):
            conf, state = app.servers.get(name), app.servers.state(name)
            health = "not tried yet" if not state else "worked" if state["ok"] else f"does not work: {state['error']}"
            out.append(f"{name}: {conf['user']}@{conf['address']}, {said[conf['rights']]}; {health}" + (f". {conf['note']}" if conf["note"] else ""))
        return "\n".join(out) or "None."

    @reg.tool("server_shell", "host", "Run a command on another server over SSH, never with ssh in `shell`. Its rights are the owner's decision: do not work around them. "
              "Non-interactive. Where commands wait for approval, send one complete command that is easy to read, not many small ones. "
              "To write a file there, pass its content as input and use `cat > file`.",
              params(["server", "command"], server="Name from list_servers", command="The command", input="Text for its standard input",
                     timeout_s={"type": "integer", "description": "Maximum 14400"}), owner_only=True)
    async def server_shell(ctx, server, command, input="", timeout_s=0):
        return await ctx.app.servers.run(ctx, server, command, input, timeout_s)
