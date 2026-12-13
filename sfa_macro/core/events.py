"""Thread-safe event channel from the engine thread to the GUI (or tests)."""
from __future__ import annotations

import queue
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Event:
    kind: str                 # status | state | log | stats | notify | error
    data: Any = None
    ts: float = field(default_factory=time.time)


class EventBus:
    def __init__(self, maxsize: int = 2000):
        self._q: "queue.Queue[Event]" = queue.Queue(maxsize=maxsize)
        self.dropped = 0

    def emit(self, kind: str, data: Any = None) -> None:
        ev = Event(kind, data)
        try:
            self._q.put_nowait(ev)
        except queue.Full:
            # Never block the engine on a slow consumer: drop the oldest event.
            try:
                self._q.get_nowait()
            except queue.Empty:
                pass
            self.dropped += 1
            try:
                self._q.put_nowait(ev)
            except queue.Full:
                pass

    def drain(self, limit: int = 1000) -> list[Event]:
        out = []
        for _ in range(limit):
            try:
                out.append(self._q.get_nowait())
            except queue.Empty:
                break
        return out
