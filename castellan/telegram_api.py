"""The few calls of the Telegram Bot API that are needed, over httpx.

The bot token is part of every address. So errors are described here in our own words and never carry an address, a request or the
original exception, whose texts could.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from . import log

HOST = "https://api.telegram.org"
MAX_DOWNLOAD = 20_000_000
MAX_UPLOAD = 50_000_000
MAX_PHOTO = 10_000_000


class TelegramError(Exception):
    """`code` is Telegram's error code, or 0 when there was no usable answer."""

    def __init__(self, code: int, text: str, retry_after: float = 0):
        super().__init__(log.redact(f"Telegram: {text}"[:300]))
        self.code, self.text, self.retry_after = code, text, retry_after


class Api:
    def __init__(self, token: str, transport: httpx.AsyncBaseTransport | None = None):
        log.register_secrets([token])
        self._token = token
        self._http = httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(30, connect=15))

    async def close(self) -> None:
        await self._http.aclose()

    async def call(self, method: str, wait: float = 30, files: dict[str, Path] | None = None, **values: Any) -> Any:
        values = {k: v for k, v in values.items() if v is not None}
        try:
            if files:
                form = {k: v if isinstance(v, str) else json.dumps(v) for k, v in values.items()}
                upload = {k: (p.name, p.read_bytes()) for k, p in files.items()}
                response = await self._http.post(f"{HOST}/bot{self._token}/{method}", data=form, files=upload, timeout=300)
            else:
                response = await self._http.post(f"{HOST}/bot{self._token}/{method}", json=values, timeout=httpx.Timeout(wait, connect=15))
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise TelegramError(0, f"no connection ({type(exc).__name__})") from None
        try:
            answer = response.json()
            if answer["ok"]:
                return answer["result"]
        except (ValueError, KeyError, TypeError):
            raise TelegramError(0, f"an answer that cannot be read (HTTP {response.status_code})") from None
        code = int(answer.get("error_code") or response.status_code)
        raise TelegramError(code, str(answer.get("description") or f"error {code}"), float((answer.get("parameters") or {}).get("retry_after") or 0))

    async def download(self, file_id: str) -> bytes:
        found = await self.call("getFile", file_id=file_id)
        if not found.get("file_path"):
            raise TelegramError(0, "the file is not available")
        data = bytearray()
        try:
            async with self._http.stream("GET", f"{HOST}/file/bot{self._token}/{found['file_path']}", timeout=120) as response:
                if response.status_code != 200:
                    raise TelegramError(response.status_code, f"the file could not be read (HTTP {response.status_code})")
                async for chunk in response.aiter_bytes():
                    data += chunk
                    if len(data) > MAX_DOWNLOAD:
                        raise TelegramError(0, "the file is too large")
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise TelegramError(0, f"the download broke off ({type(exc).__name__})") from None
        return bytes(data)
