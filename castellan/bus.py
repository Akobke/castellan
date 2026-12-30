"""In-process publish/subscribe for live updates. Durable facts go to the database."""
from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any


class Bus:
    def __init__(self) -> None:
        self._subs: set[asyncio.Queue] = set()

    def publish(self, type_: str, **data: Any) -> None:
        event = {"type": type_, "ts": time.time(), **data}
        for queue in list(self._subs):
            if queue.full():  # a slow reader loses its oldest event, never blocks the agent
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            queue.put_nowait(event)

    @contextlib.contextmanager
    def subscribe(self, size: int = 1000):
        queue: asyncio.Queue = asyncio.Queue(maxsize=size)
        self._subs.add(queue)
        try:
            yield queue
        finally:
            self._subs.discard(queue)
