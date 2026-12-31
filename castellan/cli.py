"""Command line interface."""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys
import time
from pathlib import Path

from . import __version__, container
from .backup import open_database
from .config import Config
from .db import Database
from .schema import SECRET_NAME


def _open() -> tuple[Config, Database]:
    cfg = Config()
    cfg.ensure_dirs()
    return cfg, open_database(cfg)


def _running(cfg: Config) -> bool:
    from .app import _single_instance

    lock = _single_instance(cfg.dir("run") / "castellan.lock")
    if lock:
        lock.close()
    return lock is None


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="castellan", description="Self-hosted autonomous agent")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="run the agent")
    sub.add_parser("init", help="create directories and the database")
    doctor = sub.add_parser("doctor", help="check the installation")
    doctor.add_argument("--json", action="store_true")
    password = sub.add_parser("set-password", help="set the dashboard password")
    password.add_argument("--stdin", action="store_true", help="read it from standard input")
    secret = sub.add_parser("set-secret", help="store a credential (value from a prompt or standard input)")
    secret.add_argument("name", help="DISCORD_TOKEN, TELEGRAM_TOKEN, OPENROUTER_API_KEY, ANTHROPIC_API_KEY, or MCP_<NAME> for an outside MCP server")
    owner = sub.add_parser("set-owner", help="set the Discord user ID that owns this agent")
    owner.add_argument("id")
    more = sub.add_parser("accounts", help="your other Discord accounts, with the same full access")
    more.add_argument("action", nargs="?", default="list", choices=["list", "add", "remove"])
    more.add_argument("id", nargs="?", default="")
    outside = sub.add_parser("mcp", help="outside MCP servers, configured in tools/mcp.yaml").add_subparsers(dest="action", required=True)
    outside.add_parser("list", help="servers, their state and the tools agents get from them")
    outside.add_parser("test", help="connect to one server now and list its tools; starts its program for a moment").add_argument("name")
    others = sub.add_parser("servers", help="other servers that agents may use over SSH, configured in tools/servers.yaml or the dashboard").add_subparsers(dest="action", required=True)
    others.add_parser("list", help="servers, their rights and whether they worked")
    for name, text in (("setup", "print the command to run on that server, which allows Castellan's key"), ("trust", "show the server's fingerprint and confirm it"),
                       ("test", "connect now and look what the account may do"), ("key", "use a private key of your own, read from standard input")):
        others.add_parser(name, help=text).add_argument("name")
    pair = sub.add_parser("telegram-pair", help="connect your Telegram account: prints a one-time code to send to the bot")
    pair.add_argument("--remove", action="store_true", help="end the pairing; the bot then answers nobody")
    sub.add_parser("discord-invite", help="print the link that invites the bot with the permissions it needs")
    billing = sub.add_parser("api-billing", help="Anthropic API billing, which is off unless you enable it")
    billing.add_argument("action", choices=["status", "enable", "disable"])
    config = sub.add_parser("config", help="read, change, check and move the configuration").add_subparsers(dest="action", required=True)
    config.add_parser("status", help="folder, problems and every setting that differs from its default")
    config.add_parser("validate", help="check every file without applying anything")
    for name, text in (("get", "show a value and where it comes from"), ("set", "change a value in its file"), ("unset", "return to the default")):
        one = config.add_parser(name, help=text)
        one.add_argument("path", help="section.key, for example routing.default")
        if name == "set":
            one.add_argument("value", help="JSON, or plain text")
    versions = config.add_parser("versions", help="stored versions of a file")
    versions.add_argument("file")
    back = config.add_parser("restore", help="go back to a stored version of a file")
    back.add_argument("file")
    back.add_argument("version")
    out = config.add_parser("export", help="write the configuration to an archive, without credentials")
    out.add_argument("file", type=Path, nargs="?")
    config.add_parser("import", help="apply an exported configuration").add_argument("file", type=Path)
    task = sub.add_parser("task", help="queue a task for the running agent")
    task.add_argument("objective")
    task.add_argument("--role", default="general")
    task.add_argument("--model", default="")
    tasks = sub.add_parser("tasks", help="list tasks")
    tasks.add_argument("--state", default="")
    back = sub.add_parser("backup", help="write a backup archive")
    back.add_argument("--with-secrets", action="store_true")
    back.add_argument("--verify", action="store_true", help="read the archive back, check it, and say what it does not contain")
    back.add_argument("--with-artifacts", action="store_true", help="include generated and uploaded files")
    rest = sub.add_parser("restore", help="restore a backup archive (service must be stopped)")
    rest.add_argument("archive", type=Path)
    exp = sub.add_parser("export", help="write all data as JSON")
    exp.add_argument("file", type=Path)
    test = sub.add_parser("verify", help="check database, service, Discord and a test chat; costs and posts nothing")
    test.add_argument("--stage", choices=["code", "stopped", "all"], default="all", help="code: only the test chat; stopped: everything that needs no running agent")
    test.add_argument("--wait", type=float, default=0, help="seconds to wait for the service and Discord")
    test.add_argument("--discord-optional", action="store_true", help="a missing connection to a chat platform is only a warning")
    test.add_argument("--was-connected", action="store_true", help="only say whether the chat platforms that are set up are connected: yes, no or unknown")
    update = sub.add_parser("self-update", help="manage a proposed self-update")
    update.add_argument("action", choices=["status", "apply", "rollback", "prepare"], help="prepare is used by update.sh")
    unit = sub.add_parser("service-file", help="print the service definition that install.sh installs")
    unit.add_argument("kind", choices=["systemd", "launchd"])
    args = parser.parse_args(argv)

    try:
        sys.exit(_dispatch(args) or 0)
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.", file=sys.stderr)
        sys.exit(130)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)


def _dispatch(args) -> int | None:
    if args.command == "serve":
        from .app import serve

        return serve()
    if args.command == "doctor":
        from . import doctor

        return doctor.run(Config(), args.json)
    if args.command == "verify":  # before _open, which would already migrate the database
        from . import verify

        cfg = Config()
        if args.was_connected:
            state = verify.pulse(cfg)
            print("unknown" if state is None else "yes" if verify.connected(cfg, state) else "no")
            return None
        return verify.run(cfg, args.stage, args.wait, args.discord_optional)
    if args.command == "service-file":
        from . import service

        print(service.systemd() if args.kind == "systemd" else service.launchd(logs=str(Config().log_dir)), end="")
        return None
    if args.command == "restore":
        from . import backup

        cfg = Config()
        cfg.ensure_dirs()
        if _running(cfg):
            raise RuntimeError("stop the service first")
        safety = backup.restore(cfg, args.archive)
        _open()[1].close()
        print("Restored." + (f" The previous state is in {safety}" if safety else ""))
        return None

    cfg, db = _open()
    try:
        if args.command == "init":
            print(f"Configuration: {cfg.config_dir}\nData:          {cfg.home}\nLogs:          {cfg.log_dir}")
        elif args.command == "set-password":
            from .web.auth import hash_password

            value = sys.stdin.readline().rstrip("\n") if args.stdin else getpass.getpass("New dashboard password (at least 10 characters): ")
            if not args.stdin and getpass.getpass("Repeat: ") != value:
                raise ValueError("the passwords differ")
            cfg.secrets.set("DASHBOARD_PASSWORD_HASH", hash_password(value))
            db.execute("DELETE FROM web_sessions")
            print("Password set.")
        elif args.command == "mcp":
            return _mcp(cfg, args)
        elif args.command == "servers":
            return _servers(cfg, db, args)
        elif args.command == "set-secret":
            if args.name not in cfg.secrets.names() and not SECRET_NAME.fullmatch(args.name) or args.name == "DASHBOARD_PASSWORD_HASH":
                raise ValueError("use DISCORD_TOKEN, TELEGRAM_TOKEN, OPENROUTER_API_KEY, ANTHROPIC_API_KEY, or MCP_<NAME> with capital letters, digits and _ (castellan set-password for the dashboard)")
            value = getpass.getpass(f"{args.name}: ") if sys.stdin.isatty() else sys.stdin.readline().strip()
            cfg.secrets.set(args.name, value.strip())
            print("Stored.")
        elif args.command == "config":
            _config(cfg, db, args)
        elif args.command == "set-owner":
            if not args.id.isdigit():
                raise ValueError("this must be your numeric user ID, not a name: in Discord, turn on Developer Mode, right-click your name and copy the ID")
            cfg.configure({"access.owner_id": int(args.id)}, "cli")
            db.audit("cli", "config.change", "access.owner_id")
            print(f"Owner set to {args.id}.")
        elif args.command == "accounts":
            main, more = int(cfg.get("access.owner_id") or 0), [int(i) for i in cfg.get("access.accounts")]
            if args.action != "list":
                if not args.id.isdigit():
                    raise ValueError("give the numeric user ID, not a name: in Discord, turn on Developer Mode, right-click the account and copy the ID")
                if int(args.id) == main:
                    raise ValueError("that is your main account; change it with castellan set-owner")
                more = [i for i in more if i != int(args.id)] + ([int(args.id)] if args.action == "add" else [])
                cfg.configure({"access.accounts": more}, "cli")
                db.audit("cli", "config.change", "access.accounts")
            print(f"{main or 'none'}  main account, gets the messages\n" + "".join(f"{i}  full access\n" for i in more), end="")
        elif args.command == "telegram-pair":
            return _pair(cfg, db, args.remove)
        elif args.command == "discord-invite":
            _invite(cfg)
        elif args.command == "api-billing":
            _billing(cfg, db, args.action)
        elif args.command == "task":
            _queue(cfg, db, args)
        elif args.command == "tasks":
            where, params = ("WHERE state=?", (args.state,)) if args.state else ("", ())
            for t in db.all(f"SELECT id, state, title FROM tasks {where} ORDER BY created DESC LIMIT 30", params):
                print(f"{t['id']}  {t['state']:<10} {t['title']}")
        elif args.command == "backup":
            from . import backup

            archive = backup.create(cfg, args.with_secrets, include_artifacts=args.with_artifacts)
            print(archive)
            if args.verify:
                print(f"Read back and checked: {backup.verify(cfg, archive)}.")
                print(f"Not in the backup: {', '.join(backup.left_out(cfg, archive)) or 'nothing from the data folder'}. Also not: the sign-ins of Claude Code and Codex.")
        elif args.command == "export":
            from . import backup

            args.file.touch(0o600)
            args.file.write_text(backup.export(cfg))
            print(args.file)
        elif args.command == "self-update":
            from .app import App

            dev = App(cfg, db).selfdev
            if args.action == "status":
                print(json.dumps(dev.status(), indent=2))
            elif container.inside():
                raise RuntimeError(container.UPDATE)
            elif args.action == "prepare":
                if _running(cfg):  # a copy made now would miss what arrives until it stops
                    raise RuntimeError("the agent is still running; stop it first")
                previous, commit = (asyncio.run(dev._git("rev-parse", ref)) for ref in ("HEAD", "@{upstream}"))
                dev.prepare(previous, commit)
                db.set_setting("self_update.previous", previous)
                db.audit("cli", "update.prepare", f"{previous[:10]} -> {commit[:10]}")
                print("Ready to update.")
            else:
                print(asyncio.run(getattr(dev, args.action)("cli")))
                print("Restart the service to activate it.")
    finally:
        db.close()
    return None


def _servers(cfg: Config, db: Database, args) -> int | None:
    from .servers import Servers

    known = Servers(cfg, db)
    if args.action == "list":
        for name, conf in known.all().items():
            state = known.state(name)
            health = "off" if not conf["enabled"] else "identity not confirmed" if not conf["host_key"] else "not tested" if not state else "worked" if state["ok"] else state["error"]
            print(f"{name}  {conf['user']}@{conf['address']}:{conf['port']}  {conf['rights']}  {health}")
        if not known.all():
            print("No servers are configured. Add them in the dashboard under Servers; docs/SERVERS.md explains it.")
    elif args.action == "setup":
        print(known.setup(args.name, asyncio.run(known.public_key(args.name))))
    elif args.action == "key":
        known.get(args.name)
        if sys.stdin.isatty():
            raise RuntimeError(f"give the file as input: castellan servers key {args.name} < file")
        asyncio.run(known.store_key(args.name, sys.stdin.read()))
        print("Stored.")
    elif args.action == "trust":
        found = asyncio.run(known.scan(args.name))
        print(f"{args.name} shows this {found['type']}{', the one you confirmed' if found['same'] else ', which is NOT the one you confirmed' if found['known'] else ''}:\n  {found['fingerprint']}")
        if not found["same"]:
            print("Compare it with what this prints on the server:\n  for f in /etc/ssh/ssh_host_*.pub; do ssh-keygen -lf $f; done")
            if input("Is it there? [y/N] ").strip().lower() not in ("y", "yes"):
                print("Nothing was changed.")
                return 1
            cfg.configure(known.changed(args.name, {"host_key": found["host_key"]}), "cli")
            print("Confirmed.")
    elif args.action == "test":
        state = asyncio.run(known.test(args.name))
        if not state["ok"]:
            raise RuntimeError(state["error"])
        print(f"{args.name} works." + (" The account may become root." if state["root"] else " The account cannot become root."))
    return None


def _mcp(cfg: Config, args) -> int | None:
    from . import log, mcp_client

    log.register_secrets(cfg.secrets.values())
    if args.action == "test":
        server, problem = asyncio.run(mcp_client.probe(cfg, args.name))
        for tool in server.tools:
            print(f"{'+' if server.offered(tool.name) else '-'} {mcp_client.plain(tool.name, 100)}{' (only reads)' if server.reads_only(tool) else ''}: {mcp_client.plain(tool.description, 150)}")
            if server.offered(tool.name):
                try:
                    mcp_client.clean_schema(tool.input_schema)
                except ValueError as exc:
                    print(f"  not usable: {exc}")
        for line in server.stderr[-5:] if problem else []:
            print(f"  it wrote: {line}")
        if problem:
            raise RuntimeError(f"{args.name}: {problem}")
        offered = sum(server.offered(t.name) for t in server.tools)
        print(f"\n{args.name} works. {offered} of {len(server.tools)} tools are allowed (+). Change allow_tools in tools/mcp.yaml to offer others.")
        return None
    running = mcp_client.running_state(cfg)
    states = {s["name"]: s for s in running or []}
    for name, conf in cfg.get("mcp.servers").items():
        conf, state = mcp_client.settings(conf), states.get(name)
        tools = [t["offered_as"] for t in state["tools"] if t["offered_as"]] if state else []
        print(f"{name}  {conf['transport']}  {'off' if not conf['enabled'] else state['state'] if state else 'the agent is not running' if running is None else 'new'}"
              + (f": {state['error']}" if state and state["error"] else ""))
        print(f"  tools for agents: {', '.join(tools) or 'none'}" + ("" if conf["allow_tools"] else "  (allow_tools is empty; castellan mcp test shows what there is)"))
        for tool in state["tools"] if state else []:
            if tool["why_not"] not in ("", "denied", "not in allow_tools"):
                print(f"  left out: {tool['name']}: {tool['why_not']}")
    if not cfg.get("mcp.servers"):
        print("No MCP servers are configured. docs/MCP.md shows how.")
    elif missing := mcp_client.agents_without_group(cfg):
        print(f"\nThese agents do not get the tools, because you edited their files before: {', '.join(missing)}.\nAdd mcp to the line `tools: [...]` in agents/<name>.yaml.")
    return None


def _pair(cfg: Config, db: Database, remove: bool) -> int | None:
    from . import pairing, verify

    if remove:
        pairing.close(db)
        cfg.configure({"access.telegram_id": 0}, "cli")
        db.audit("cli", "config.change", "access.telegram_id")
        print("The pairing has ended. The bot answers nobody.")
        return None
    token = cfg.secrets.get("TELEGRAM_TOKEN")
    if not token:
        raise ValueError("store the bot token first: castellan set-secret TELEGRAM_TOKEN (docs/TELEGRAM.md shows how to get one)")
    until = time.time() + 20  # a running agent notices a new token within seconds
    while (bot := db.setting("telegram.bot") or {}).get("id") != (int(token.partition(":")[0]) if token.partition(":")[0].isdigit() else -1):
        state = verify.pulse(cfg)
        if time.time() > until or not state:
            why = verify.platform_state(state, "telegram")["state"]
            raise ValueError(f"the bot is not connected ({why}). The agent must run, and the token must be right")
        time.sleep(0.5)
    if not verify.pulse(cfg):
        raise ValueError("the agent is not running. Start it first")
    if owner := cfg.get("access.telegram_id"):
        print(f"The Telegram account {owner} is paired now. A new pairing replaces it.")
    code = pairing.open_code(db)
    print(f"Send this code to @{bot['username']} in Telegram within {pairing.MINUTES} minutes:\n\n    {code}\n\nOr open https://t.me/{bot['username']}?start={code} and press Start.\nWaiting…", flush=True)
    tries = 0
    try:
        while (state := pairing.state(db))["open"]:
            if state["tries"] != tries:
                tries = state["tries"]
                print(f"A wrong code arrived ({tries} of {pairing.TRIES}).", flush=True)
            time.sleep(0.5)
    except KeyboardInterrupt:
        pairing.close(db)
        raise
    if done := state["done"]:
        print(f"Paired with {done['name']} ({done['id']}). If that is not you, run: castellan telegram-pair --remove")
        return None
    pairing.close(db)
    raise ValueError("too many wrong codes. Run the command again for a new one" if state["tries"] >= pairing.TRIES else "the code has expired. Run the command again for a new one")


def _invite(cfg: Config) -> None:
    import base64

    from .discord_workspace import PERMISSIONS, invite_url

    token = cfg.secrets.get("DISCORD_TOKEN")
    if not token:
        raise ValueError("store the bot token first: castellan set-secret DISCORD_TOKEN")
    head = token.split(".")[0]
    ident = int(base64.b64decode(head + "=" * (-len(head) % 4)))  # a token starts with the application's ID
    print(invite_url(ident, int(cfg.get("discord.guild_id") or 0)))
    print("\nPermissions requested (never Administrator):")
    for name, why in PERMISSIONS.items():
        print(f"  {name.replace('_', ' '):<26} {why}")


def _billing(cfg: Config, db: Database, action: str) -> None:
    from .access import OWNER
    from .app import App

    app = App(cfg, db)
    if action == "disable":
        print(app.disable_api_billing(OWNER, "cli"))
    elif action == "enable":
        if not cfg.secrets.get("ANTHROPIC_API_KEY"):
            raise ValueError("store a key first: castellan set-secret ANTHROPIC_API_KEY")
        print("The Anthropic API is billed per token to your Console account, separately from your Claude plan.")
        print(f"Limits: ${cfg.get('anthropic.run_limit_usd')} per run, ${cfg.get('anthropic.daily_limit_usd')} per day, ${cfg.get('anthropic.monthly_limit_usd')} per month.")
        if input("Type 'enable' to allow it: ").strip() != "enable":
            print("Nothing changed.")
            return
        print(app._api_billing("cli"))
    else:
        state = app.providers["anthropic"].authorization()
        print("on" if state else "off")


def _config(cfg: Config, db: Database, args) -> None:
    from . import backup

    done: list[str] = []
    if args.action == "validate":
        problems = cfg._build({f: cfg.read(f) for f in cfg.file_names()})[1]
        for p in problems:
            print(f"{p['file']}: {p['message']}")
        if problems:
            raise ValueError(f"{len(problems)} problem(s)")
        print("Every configuration file is valid.")
    elif args.action == "status":
        print(f"Configuration: {cfg.config_dir}\nData:          {cfg.home}\nLogs:          {cfg.log_dir}")
        for p in cfg.problems:
            print(f"PROBLEM {p['file']}: {p['message']}")
        for d in cfg.describe():
            if d["overridden"]:
                print(f"{d['path']} = {json.dumps(d['value'])}  ({d['source']}{', needs a restart' if d['restart'] else ''})")
    elif args.action == "get":
        if cfg.get(args.path) is None:
            raise ValueError(f"unknown setting: {args.path}")
        print(json.dumps(cfg.get(args.path), indent=2))
        print(f"from {cfg.source(args.path)}", file=sys.stderr)
    elif args.action in ("set", "unset"):
        value = None
        if args.action == "set":
            try:
                value = json.loads(args.value)
            except ValueError:
                value = args.value
        done = cfg.configure({args.path: value}, "cli")
        print("Saved. A running agent picks it up within seconds.")
    elif args.action == "versions":
        for v in cfg.versions(args.file):
            print(f"{v['id']}  {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(v['created']))}")
    elif args.action == "restore":
        done = cfg.save(args.file, cfg.version_text(args.file, args.version), "cli")
        print("Restored.")
    elif args.action == "export":
        print(backup.export_config(cfg, args.file))
    elif args.action == "import":
        done = backup.import_config(cfg, args.file, "cli")
        print("Imported. Changed: " + (", ".join(done) or "nothing"))
    if done:
        db.audit("cli", "config.change", ", ".join(done))


def _queue(cfg: Config, db: Database, args) -> None:
    from .app import App

    task = App(cfg, db).orchestrator.submit(args.objective, role=args.role, model=args.model)
    print(f"Queued {task['id']}." + ("" if _running(cfg) else " The agent is not running; it will start when the service does."))
