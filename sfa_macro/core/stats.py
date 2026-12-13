"""Session statistics (thread-safe)."""
from __future__ import annotations

import threading
from collections import defaultdict, deque
from typing import Optional

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None


class SessionStats:
    def __init__(self, clock):
        self.clock = clock
        self._lock = threading.Lock()
        self.reset()
        self._proc = psutil.Process() if psutil else None
        if self._proc:
            self._proc.cpu_percent(None)

    def reset(self) -> None:
        with getattr(self, "_lock", threading.Lock()):
            self.started_at: Optional[float] = None
            self.active_seconds = 0.0
            self._active_since: Optional[float] = None
            self.counters: dict[str, float] = defaultdict(float)
            self.info: dict[str, object] = {}          # module readings (e.g. the Range monitor)
            self.errors: deque = deque(maxlen=100)    # (wall time, message) for the error history
            self.state_seconds: dict[str, float] = defaultdict(float)
            self._state: Optional[str] = None
            self._state_since: Optional[float] = None
            self._capture_times: deque = deque(maxlen=60)

    # session timing --------------------------------------------------------
    def session_started(self) -> None:
        with self._lock:
            now = self.clock.now()
            if self.started_at is None:
                self.started_at = now
            self._active_since = now

    def session_paused(self) -> None:
        with self._lock:
            if self._active_since is not None:
                self.active_seconds += self.clock.now() - self._active_since
                self._active_since = None

    def elapsed(self) -> float:
        with self._lock:
            return 0.0 if self.started_at is None else self.clock.now() - self.started_at

    def active(self) -> float:
        with self._lock:
            extra = 0.0 if self._active_since is None else self.clock.now() - self._active_since
            return self.active_seconds + extra

    # counters ---------------------------------------------------------------
    def inc(self, key: str, n: float = 1) -> None:
        with self._lock:
            self.counters[key] += n

    def get(self, key: str) -> float:
        with self._lock:
            return self.counters.get(key, 0)

    def set_info(self, key: str, value: object) -> None:
        with self._lock:
            self.info[key] = value

    def record_error(self, message: str) -> None:
        import time as _time
        with self._lock:
            self.errors.append((_time.time(), message))

    def record_state(self, state: str) -> None:
        with self._lock:
            now = self.clock.now()
            if self._state is not None and self._state_since is not None:
                self.state_seconds[self._state] += now - self._state_since
            self._state = state
            self._state_since = now

    def record_capture(self) -> None:
        with self._lock:
            self._capture_times.append(self.clock.now())

    # snapshot ---------------------------------------------------------------
    def snapshot(self) -> dict:
        elapsed = self.elapsed()
        active = self.active()
        with self._lock:
            caps = list(self._capture_times)
            c = self.counters
            snap = {
                "elapsed_s": elapsed,
                "active_s": active,
                "info": {k: (dict(v) if isinstance(v, dict) else v) for k, v in self.info.items()},
                "errors_recent": list(self.errors)[-20:],
                "state_seconds": dict(self.state_seconds),
            }
            for key in ("readings_ok", "readings_failed", "gates", "stalls", "disconnects", "notifications",
                        "watcher_matches", "watcher_actions", "clicks", "keys", "failures", "errors",
                        "captures", "skipped_inputs", "readings_rejected", "readings_corrected"):
                snap[key] = int(c.get(key, 0))
        if len(caps) >= 2 and caps[-1] > caps[0]:
            snap["capture_fps"] = (len(caps) - 1) / (caps[-1] - caps[0])
        else:
            snap["capture_fps"] = None
        if self._proc is not None:
            try:
                snap["cpu_percent"] = self._proc.cpu_percent(None)
                snap["rss_mb"] = self._proc.memory_info().rss / 1e6
            except Exception:  # noqa: BLE001
                pass
        return snap
