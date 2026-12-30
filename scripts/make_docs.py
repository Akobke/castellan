#!/usr/bin/env python3
"""Writes the reference tables in docs/ from the code, so they cannot drift apart. tests/test_docs.py checks that they are current."""
import json
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def cell(text) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def settings() -> str:
    from castellan import schema

    out = []
    for file in schema.FILES:
        out += [f"### {file}", "", "| Setting | Default | Meaning |", "|---|---|---|"]
        for s in schema.SETTINGS.values():
            if s.file == file:
                value = json.dumps(s.default, ensure_ascii=False)
                value = "see `castellan config get " + s.path + "`" if len(value) > 90 else f"`{cell(value)}`"
                extra = (f" One of: {', '.join(c or '(empty)' for c in s.choices)}." if s.choices else "") + (" Needs a restart." if s.restart else "")
                out.append(f"| `{s.path}` | {value} | {cell(s.help)}{cell(extra) and ' ' + cell(extra)} |")
        out.append("")
    return "\n".join(out)


def agent_keys() -> str:
    from castellan.schema import AGENT_KEYS, TOOL_GROUPS

    rows = [f"| `{k}` | `{cell(json.dumps(d))}` | {cell(h)} |" for k, (d, h) in AGENT_KEYS.items()]
    return "\n".join(["| Key | Default | Meaning |", "|---|---|---|", *rows, "", "Tool groups: " + ", ".join(f"`{g}`" for g in TOOL_GROUPS) + "."])


def commands() -> str:
    import discord
    from discord import app_commands

    from castellan.discord_commands import register

    tree = app_commands.CommandTree(discord.Client(intents=discord.Intents.none()))
    register(MagicMock(), tree, discord.Object(1))
    rows = []
    for c in sorted(tree.get_commands(guild=discord.Object(1)), key=lambda c: c.name):
        options = " ".join(f"`{p.name}`" if p.required else f"`[{p.name}]`" for p in c.parameters)
        rows.append(f"| `/{c.name}` | {options} | {cell(c.description)} | {'owner' if c.default_permissions else 'everyone, own things only'} |")
    return "\n".join(["| Command | Options | What it does | Who |", "|---|---|---|---|", *rows])


TABLES = {"docs/CONFIGURATION.md": {"settings": settings, "agent-keys": agent_keys}, "docs/DISCORD.md": {"commands": commands}}


def render(file: str) -> str:
    text = (ROOT / file).read_text()
    for name, make in TABLES[file].items():
        pattern = rf"(<!-- generated: {name} -->\n).*?(\n<!-- end -->)"
        assert re.search(pattern, text, re.S), f"{file} has no place for {name}"
        text = re.sub(pattern, lambda m, body=make(): m[1] + body + m[2], text, flags=re.S)
    return text


if __name__ == "__main__":
    for name in TABLES:
        (ROOT / name).write_text(render(name))
