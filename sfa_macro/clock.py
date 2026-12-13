"""Time sources.

Everything that waits or measures time goes through a :class:`Clock` so the whole
engine can be driven by a :class:`VirtualClock` in tests (hours of simulated
play in seconds, fully deterministic).
"""
from __future__ import annotations

import sys
import threading
import time
from typing import Optional, Protocol


class Clock(Protocol):
    def now(self) -> float:
        """Monotonic time in seconds."""

    def wait(self, seconds: float, event: Optional[threading.Event] = None) -> bool:
        """Sleep for *seconds* or until *event* is set. Returns ``True`` if the event fired."""

    def sleep_until(self, deadline: float, event: Optional[threading.Event] = None) -> bool:
        """Precise sleep until ``now() >= deadline``. Returns ``True`` if the event fired."""


class RealClock:
    """Wall-clock implementation using :func:`time.perf_counter`."""

    # Below this many seconds we busy-wait: OS sleep granularity on macOS is
    # ~1 ms, but scheduler wake-ups can overshoot by several ms under load.
    # Windows waits can overshoot by a whole 15.6 ms tick if the 1 ms timer
    # resolution is not granted, so spin for the last 16 ms there (only before
    # the throw click, so the CPU cost is negligible).
    SPIN_THRESHOLD = 0.016 if sys.platform == "win32" else 0.004

    def now(self) -> float:
        return time.perf_counter()

    def wait(self, seconds: float, event: Optional[threading.Event] = None) -> bool:
        if seconds <= 0:
            return bool(event and event.is_set())
        if event is None:
            time.sleep(seconds)
            return False
        return event.wait(seconds)

    def sleep_until(self, deadline: float, event: Optional[threading.Event] = None) -> bool:
        while True:
            remaining = deadline - self.now()
            if event is not None and event.is_set():
                return True
            if remaining <= 0:
                return False
            if remaining > self.SPIN_THRESHOLD:
                # Sleep most of the way, wake early and spin for the rest.
                if self.wait(remaining - self.SPIN_THRESHOLD, event):
                    return True
            # Short spin; yield the GIL so other threads keep running.
            time.sleep(0)


class VirtualClock:
    """Deterministic clock: waiting advances time instantly.

    Simulation code reads :meth:`now` to compute what the "screen" shows, so the
    engine experiences exactly the timing it would in real life, minus the waiting.

    ``limit`` (optional) is a horizon set by a test driver: a wait that would
    pass it blocks in real time until the driver moves the horizon or the wait's
    event fires (waits without an event are never held back). This keeps the
    engine thread from running arbitrarily far ahead of the driver's checks.
    """

    def __init__(self, start: float = 1000.0, min_step: float = 0.0):
        self._t = float(start)
        self._lock = threading.Lock()
        self.min_step = min_step
        self.limit: Optional[float] = None

    def now(self) -> float:
        with self._lock:
            return self._t

    def advance(self, seconds: float) -> None:
        """Driver-side: move time forward (not subject to ``limit``)."""
        with self._lock:
            self._t += max(0.0, seconds)

    def _advance_to(self, target: float, event: Optional[threading.Event]) -> bool:
        while True:
            if event is not None and event.is_set():
                return True
            with self._lock:
                lim = self.limit
                # Uninterruptible waits (e.g. holding a button) never block, so a
                # driver that stops calling run() cannot leave input held.
                if lim is None or target <= lim or event is None:
                    self._t = max(self._t, target)
                    return False
                if lim > self._t:
                    self._t = lim
            time.sleep(0.0005)

    def wait(self, seconds: float, event: Optional[threading.Event] = None) -> bool:
        if event is not None and event.is_set():
            return True
        with self._lock:
            target = self._t + max(seconds, self.min_step)
        self._advance_to(target, event)
        return bool(event and event.is_set())

    def sleep_until(self, deadline: float, event: Optional[threading.Event] = None) -> bool:
        if event is not None and event.is_set():
            return True
        self._advance_to(deadline, event)
        return bool(event and event.is_set())
