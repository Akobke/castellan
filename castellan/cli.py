"""Command line interface."""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys
from pathlib import Path

from . import __version__
from .config import Config
from .db import Database


def _open() -> tuple[Config, Database]:
    cfg = Config()
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    db.migrate()
    cfg.db_path.chmod(0o600)
    cfg.set_overrides(db.setting("config.overrides", {}))
    return cfg, db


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
    secret = sub.add_parser("set-secret", help="store a secret in .env (value from a prompt or standard input)")
    secret.add_argument("name", choices=["DISCORD_TOKEN", "OPENROUTER_API_KEY"])
    setting = sub.add_parser("config", help="show or change a setting")
    setting.add_argument("path", nargs="?")
    setting.add_argument("value", nargs="?", help="JSON value, or plain text")
    task = sub.add_parser("task", help="queue a task for the running agent")
    task.add_argument("objective")
    task.add_argument("--role", default="general")
    task.add_argument("--model", default="")
    tasks = sub.add_parser("tasks", help="list tasks")
    tasks.add_argument("--state", default="")
    back = sub.add_parser("backup", help="write a backup archive")
    back.add_argument("--with-secrets", action="store_true")
    rest = sub.add_parser("restore", help="restore a backup archive (service must be stopped)")
    rest.add_argument("archive", type=Path)
    exp = sub.add_parser("export", help="write all data as JSON")
    exp.add_argument("file", type=Path)
    update = sub.add_parser("self-update", help="manage a proposed self-update")
    update.add_argument("action", choices=["status", "apply", "rollback"])
    args = parser.parse_args(argv)

    try:
        sys.exit(_dispatch(args) or 0)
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
            print(f"Ready: {cfg.home}")
        elif args.command == "set-password":
            from .web.auth import hash_password

            value = sys.stdin.readline().rstrip("\n") if args.stdin else getpass.getpass("New dashboard password: ")
            if not args.stdin and getpass.getpass("Repeat: ") != value:
                raise ValueError("the passwords differ")
            cfg.secrets.set("DASHBOARD_PASSWORD_HASH", hash_password(value))
            db.execute("DELETE FROM web_sessions")
            print("Password set.")
        elif args.command == "set-secret":
            value = getpass.getpass(f"{args.name}: ") if sys.stdin.isatty() else sys.stdin.readline().strip()
            cfg.secrets.set(args.name, value.strip())
            print("Stored.")
        elif args.command == "config":
            _config(cfg, db, args)
        elif args.command == "task":
            _queue(cfg, db, args)
        elif args.command == "tasks":
            where, params = ("WHERE state=?", (args.state,)) if args.state else ("", ())
            for t in db.all(f"SELECT id, state, title FROM tasks {where} ORDER BY created DESC LIMIT 30", params):
                print(f"{t['id']}  {t['state']:<10} {t['title']}")
        elif args.command == "backup":
            from . import backup

            print(backup.create(cfg, args.with_secrets))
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
            else:
                print(asyncio.run(getattr(dev, args.action)("cli")))
                print("Restart the service to activate it.")
    finally:
        db.close()
    return None


def _config(cfg: Config, db: Database, args) -> None:
    from .app import App

    if not args.path:
        print(json.dumps(cfg.data, indent=2))
    elif args.value is None:
        print(json.dumps(cfg.get(args.path), indent=2))
    else:
        try:
            value = json.loads(args.value)
        except ValueError:
            value = args.value
        App(cfg, db).configure({args.path: value}, "cli")
        print("Saved." + (" Restart the service to apply it." if _running(cfg) else ""))


def _queue(cfg: Config, db: Database, args) -> None:
    from .app import App

    task = App(cfg, db).orchestrator.submit(args.objective, role=args.role, model=args.model)
    print(f"Queued {task['id']}." + ("" if _running(cfg) else " The agent is not running; it will start when the service does."))
