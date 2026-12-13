"""The only path by which the macro is allowed to send input.

Every mouse/keyboard event goes through :class:`SafeInput`, which enforces:

* the engine is running (pause / stop / emergency stop take effect *between
  any two events*, not at the end of a sequence);
* Roblox is the frontmost application;
* the target point lies inside the Roblox window's content area;
* global click and key rate limits (token buckets);
* "mouse override": if the user moves the mouse, the macro yields at once;
* buttons/keys pressed by the macro are always released, even on errors.
"""
from __future__ import annotations

import logging
import math
import threading
from typing import Optional

from ..config import SafetyConfig
from ..platform.base import Platform, WindowInfo
from .state import InputBlocked, StopRequested, UserOverride

log = logging.getLogger(__name__)


class Control:
    """Shared run flags between the GUI/hotkey threads and the engine thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self.stop_event = threading.Event()     # stop the engine
        self.pause_event = threading.Event()    # pause requested
        self.halt_event = threading.Event()     # either of the above → set; used to interrupt waits

    # The lock makes "clear pause" atomic with respect to "stop": without it a stop
    # landing between the check and the clear could leave halt_event cleared.
    def request_stop(self):
        with self._lock:
            self.stop_event.set()
            self.halt_event.set()

    def request_pause(self):
        with self._lock:
            self.pause_event.set()
            self.halt_event.set()

    def clear_pause(self):
        with self._lock:
            self.pause_event.clear()
            if not self.stop_event.is_set():
                self.halt_event.clear()

    def reset(self):
        with self._lock:
            self.stop_event.clear()
            self.pause_event.clear()
            self.halt_event.clear()

    @property
    def halted(self) -> bool:
        return self.halt_event.is_set() or self.stop_event.is_set()


class RateLimiter:
    def __init__(self, clock, rate_per_s: float, burst: Optional[float] = None):
        self.clock = clock
        self.rate = rate_per_s
        self.capacity = burst if burst is not None else max(1.0, rate_per_s)
        self.tokens = self.capacity
        self.last = clock.now()
        self._lock = threading.Lock()

    def configure(self, rate_per_s: float) -> None:
        with self._lock:
            self.rate = rate_per_s
            self.capacity = max(1.0, rate_per_s)
            self.tokens = min(self.tokens, self.capacity)

    def try_acquire(self) -> bool:
        with self._lock:
            now = self.clock.now()
            self.tokens = min(self.capacity, self.tokens + (now - self.last) * self.rate)
            self.last = now
            if self.tokens >= 1.0:
                self.tokens -= 1.0
                return True
            return False


class SafeInput:
    EDGE_MARGIN_PT = 3.0

    def __init__(self, platform: Platform, clock, cfg: SafetyConfig, control: Control, stats=None):
        self.platform = platform
        self.clock = clock
        self.cfg = cfg
        self.control = control
        self.stats = stats
        self.window: Optional[WindowInfo] = None
        self._lock = threading.RLock()
        self._expected_cursor: Optional[tuple[float, float]] = None
        self._mouse_down = False
        self._keys_down: set[str] = set()
        self.click_limiter = RateLimiter(clock, cfg.max_clicks_per_sec)
        self.key_limiter = RateLimiter(clock, cfg.max_keys_per_sec)

    def configure(self, cfg: SafetyConfig) -> None:
        self.cfg = cfg
        self.click_limiter.configure(cfg.max_clicks_per_sec)
        self.key_limiter.configure(cfg.max_keys_per_sec)

    def bind_window(self, window: Optional[WindowInfo]) -> None:
        self.window = window

    # ----------------------------------------------------------- guards
    def checkpoint(self) -> None:
        if self.control.halted:
            raise StopRequested()

    def rebaseline_cursor(self) -> None:
        """Accept wherever the cursor currently is (after pauses, focus changes...)."""
        try:
            self._expected_cursor = self.platform.cursor_position()
        except Exception:  # noqa: BLE001
            self._expected_cursor = None

    def check_user_override(self) -> None:
        if not self.cfg.mouse_override_enabled:
            return
        cur = self.platform.cursor_position()
        if self._expected_cursor is None:
            self._expected_cursor = cur
            return
        dx = cur[0] - self._expected_cursor[0]
        dy = cur[1] - self._expected_cursor[1]
        if math.hypot(dx, dy) > self.cfg.mouse_override_px:
            self._expected_cursor = cur
            raise UserOverride("Mouse moved by the user")

    def _guard(self, point: Optional[tuple[float, float]] = None) -> WindowInfo:
        self.checkpoint()
        win = self.window
        if win is None:
            raise InputBlocked("Game window unknown")
        if self.cfg.require_focus and not self.platform.is_frontmost(win):
            raise InputBlocked("Roblox is not the active window")
        self.check_user_override()
        if point is not None and not win.contains(point[0], point[1], self.EDGE_MARGIN_PT):
            raise InputBlocked(f"Refusing input outside the Roblox window at {point}")
        return win

    # ----------------------------------------------------------- mouse
    def move_to(self, x: float, y: float) -> None:
        with self._lock:
            self._guard((x, y))
            self.platform.mouse_move(x, y)
            self._expected_cursor = (x, y)

    def click_at(self, x: float, y: float, settle_s: float = 0.03, hold_s: float = 0.03) -> None:
        """Move to (x, y) — global points — and click. Interruptible between events."""
        self.move_to(x, y)
        if settle_s > 0 and self.clock.wait(settle_s, self.control.halt_event):
            raise StopRequested()
        self.click_here(hold_s)

    def click_here(self, hold_s: float = 0.02) -> None:
        """Click at the current (already validated) cursor position. Used for
        timing-critical clicks after :meth:`move_to` pre-positioned the cursor."""
        with self._lock:
            self._guard(self._expected_cursor)
            cur = self.platform.cursor_position()
            if self.window is None or not self.window.contains(cur[0], cur[1], self.EDGE_MARGIN_PT):
                raise InputBlocked("Cursor is not over the Roblox window")
            if not self.platform.point_is_unobscured(self.window, cur[0], cur[1]):
                # Posted clicks go to whatever window is under the cursor.
                raise InputBlocked("Another window covers the click point")
            if not self.click_limiter.try_acquire():
                raise InputBlocked("Click rate limit reached")
            self.platform.mouse_down()
            self._mouse_down = True
        try:
            if hold_s > 0:
                self.clock.wait(hold_s)          # never skip the release
        finally:
            with self._lock:
                if self._mouse_down:     # release_all() may already have released it
                    self.platform.mouse_up()
                    self._mouse_down = False
        if self.stats:
            self.stats.inc("clicks")

    # ----------------------------------------------------------- keyboard
    def tap_key(self, key: str, hold_s: float = 0.05) -> None:
        with self._lock:
            self._guard()
            if not self.key_limiter.try_acquire():
                raise InputBlocked("Key rate limit reached")
            self.platform.key_down(key)
            self._keys_down.add(key)
        try:
            # Holding can be interrupted by pause/stop; the key is released either way.
            self.clock.wait(hold_s, self.control.halt_event)
        finally:
            with self._lock:
                if key in self._keys_down:   # release_all() may already have released it
                    self.platform.key_up(key)
                    self._keys_down.discard(key)
        if self.stats:
            self.stats.inc("keys")
        self.checkpoint()

    # ----------------------------------------------------------- cleanup
    def release_all(self) -> None:
        """Release anything the macro is holding. Safe to call from any thread."""
        with self._lock:
            if self._mouse_down:
                try:
                    self.platform.mouse_up()
                except Exception:  # noqa: BLE001
                    log.exception("mouse_up during release_all failed")
                self._mouse_down = False
            for k in list(self._keys_down):
                try:
                    self.platform.key_up(k)
                except Exception:  # noqa: BLE001
                    log.exception("key_up during release_all failed")
                self._keys_down.discard(k)
