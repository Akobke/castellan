"""Discord's formatting, in which all texts are written, turned into the HTML that Telegram reads.

The result may still be refused, for example when marks overlap. Then the sender uses `plain`, so nothing is lost over formatting.
"""
from __future__ import annotations

import datetime as dt
import html
import re
from typing import Callable
from zoneinfo import ZoneInfo

from .surface import split

LIMIT = 4096  # characters of one message after formatting, counted by Telegram in UTF-16 units
_FORMATS = {"t": "t", "T": "T", "d": "d", "D": "D", "f": "Dt", "F": "wDt", "R": "r"}
_CLOCKS = {"t": "%H:%M", "T": "%H:%M:%S", "d": "%Y-%m-%d", "D": "%Y-%m-%d"}
_TIME = re.compile(r"<t:(-?\d{1,12})(?::([tTdDfFR]))?>")
_CHANNEL = re.compile(r"<#(\d+)>")
_FENCE = re.compile(r"^```([\w+#-]*)[^\S\n]*\n(.*?)(?:\n?^```[^\S\n]*$|\Z)", re.M | re.S)
_ALLOWED_LINK = re.compile(r"(?i)https?://|mailto:|tg://")


def size(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def parts(text: str) -> list[str]:
    """Pieces that fit into one message each, still in Discord's formatting."""
    out = split(text, 3600)
    return out if all(size(p) <= 3900 for p in out) else split(text, 1900)  # many emoji, which count double


def _clock(match: re.Match, zone: str) -> str:
    try:
        when = dt.datetime.fromtimestamp(int(match[1]), ZoneInfo(zone) if zone else None)
    except (ValueError, OverflowError, OSError):
        return match[0]
    return when.strftime(_CLOCKS.get(match[2] or "f", "%Y-%m-%d %H:%M"))


def plain(text: str, zone: str = "", channel: Callable[[str], str] = lambda ident: "") -> str:
    """Readable without any formatting."""
    text = _TIME.sub(lambda m: _clock(m, zone), text)
    text = _CHANNEL.sub(lambda m: channel(m[1]) or "a Discord channel", text)
    return re.sub(r"^-# ", "", text, flags=re.M)


def to_html(text: str, zone: str = "", channel: Callable[[str], str] = lambda ident: "") -> str:
    """`channel` gives the name behind a Discord channel ID."""
    kept: list[str] = []

    def keep(markup: str) -> str:
        kept.append(markup)
        return f"\x00{len(kept) - 1}\x00"

    def code(match: re.Match) -> str:
        body = html.escape(match[2], quote=False)
        return keep(f'<pre><code class="language-{html.escape(match[1])}">{body}</code></pre>' if match[1] else f"<pre>{body}</pre>")

    def link(match: re.Match) -> str:
        target = match[2].strip("<>")
        if not _ALLOWED_LINK.match(target):
            return match[0]
        return keep(f'<a href="{html.escape(target)}">') + match[1] + keep("</a>")

    def moment(match: re.Match) -> str:
        return keep(f'<tg-time unix="{match[1]}" format="{_FORMATS[match[2] or "f"]}">{_clock(match, zone)}</tg-time>')

    text = _FENCE.sub(code, text.replace("\x00", ""))
    text = re.sub(r"(`+)(.+?)(?<!`)\1(?!`)", lambda m: keep(f"<code>{html.escape(m[2], quote=False)}</code>"), text)
    text = _TIME.sub(moment, text)
    text = _CHANNEL.sub(lambda m: keep(html.escape(channel(m[1]) or "a Discord channel", quote=False)), text)
    text = re.sub(r"(?m)^((?:\|[^\n]*\|[^\S\n]*(?:\n|\Z)){2,})", lambda m: keep(f"<pre>{html.escape(m[1].rstrip(), quote=False)}</pre>") + "\n" * m[1].endswith("\n"), text)  # a table
    text = re.sub(r"\[([^\[\]\n]+)\]\((<[^<>\s]+>|[^()\s]+(?:\([^()\s]*\)[^()\s]*)*)\)", link, text)
    text = re.sub(r"<(https?://[^\s<>]+)>", r"\1", text)
    text = re.sub(r"https?://[^\s<>\x00]+", lambda m: keep(html.escape(m[0], quote=False)), text)  # marks inside an address are part of it
    text = html.escape(text, quote=False)
    text = re.sub(r"(?m)^((?:&gt; ?[^\n]*(?:\n|\Z))+)", lambda m: "<blockquote>" + re.sub(r"(?m)^&gt; ?", "", m[1]).rstrip("\n") + "</blockquote>" + ("\n" if m[1].endswith("\n") else ""), text)
    text = re.sub(r"(?m)^#{1,6} +(.+?)[ #]*$", lambda m: f"<b>{m[1].replace('**', '')}</b>", text)
    text = re.sub(r"(?m)^-# (.+)$", r"<i>\1</i>", text)
    text = re.sub(r"(?m)^([^\S\n]*)[-*+] (?=\S)", r"\1• ", text)
    for mark, tag in ((r"\*\*", "b"), ("__", "u"), ("~~", "s"), (r"\|\|", "tg-spoiler")):
        text = re.sub(rf"{mark}(?=\S)(.+?)(?<=\S){mark}", rf"<{tag}>\1</{tag}>", text)
    text = re.sub(r"(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=\S)\*(?![\w*])", r"<i>\1</i>", text)
    text = re.sub(r"(?<![\w_/])_(?=[^\s_])([^_\n]+?)(?<=\S)_(?![\w_])", r"<i>\1</i>", text)
    while "\x00" in text:  # a link's text may hold code
        text = re.sub(r"\x00(\d+)\x00", lambda m: kept[int(m[1])], text)
    return text
