"""The engine: a state machine on a worker thread.

Each tick:
  1. Locate the Roblox window. If it is minimized, wait; if it is gone, stop
     after a grace period.
  2. Capture and shrink the window and let every active module *observe* it.
     Observation needs no focus, so the monitor keeps working while you use
     other programs (Windows can draw Roblox even when it is covered).
  3. Classify the screen: Disconnected > Loading > watched image > the Range
     monitor's verdict (Training / Range not increasing / bar not visible).
  4. Let the highest-priority module that has something to do act (one per
     tick). An action that sends **input** (only a watcher's "click") runs
     only while Roblox is the active window and the user has left the mouse
     alone for a while; otherwise it is skipped and counted.

Failure policy: a failed action increments a consecutive-failure counter
(pause when it reaches the limit); unexpected exceptions count against an
error budget per 10 minutes (stop when exceeded). Every pause and stop
releases any held mouse button or key.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable, Optional

import cv2

from .. import APP_NAME
from ..clock import Clock, RealClock
from ..config import Profile
from ..modules.base import FeatureModule, ModuleContext, Observation
from ..modules.disconnect import DisconnectWatch
from ..modules.range_monitor import RangeMonitor
from ..modules.watchers import Watchers
from ..platform.base import CaptureUnavailable, PermissionMissing, Platform, PlatformError, WindowInfo
from ..vision.screen import is_blank_frame
from ..vision.templates import TemplateLibrary
from .events import EventBus
from .safety import Control, SafeInput
from .state import (EngineStatus, GameState, InputBlocked, ModuleStuck, PauseRequested, StopRequested,
                    UserOverride)
from .stats import SessionStats

log = logging.getLogger(__name__)

MODULE_CLASSES: list[type[FeatureModule]] = [DisconnectWatch, Watchers, RangeMonitor]


class MacroEngine:
    def __init__(self, platform: Platform, profile: Profile, templates_dir: Path,
                 clock: Optional[Clock] = None, events: Optional[EventBus] = None,
                 module_classes: Optional[list[type[FeatureModule]]] = None):
        self.platform = platform
        self.clock = clock or RealClock()
        self.events = events or EventBus()
        self._profile = profile
        self._pending_profile: Optional[tuple[Profile, Path]] = None
        self._plock = threading.Lock()
        self.control = Control()
        self.stats = SessionStats(self.clock)
        self.input = SafeInput(platform, self.clock, profile.safety, self.control, self.stats)
        self.library = TemplateLibrary(templates_dir)
        self.ctx = ModuleContext(platform, self.clock, self.input, self.control, self.stats, self.events,
                                 lambda: self._profile, self.library)
        self.modules: list[FeatureModule] = sorted((cls(self.ctx) for cls in (module_classes or MODULE_CLASSES)),
                                                   key=lambda m: m.priority)
        self.status = EngineStatus.STOPPED
        self.state = GameState.UNKNOWN
        self.last_reason = ""
        self._thread: Optional[threading.Thread] = None
        self._errors: deque[float] = deque()
        self._consecutive_failures = 0
        self._reset_timers()
        self._acting: Optional[FeatureModule] = None
        self._last_toggle = -1e9
        self._last_window: Optional[WindowInfo] = None
        self._last_stats_emit = -1e9
        self._last_frame = None
        self.on_tick: Optional[Callable[["MacroEngine"], None]] = None   # test hook

    def _reset_timers(self) -> None:
        self._missing_since: Optional[float] = None
        self._hidden_since: Optional[float] = None
        self._hidden_notified = False
        self._loading_since: Optional[float] = None
        self._loading_notified = False
        self._last_cursor: Optional[tuple[float, float]] = None
        self._user_active_at = -math.inf
        self._skip_logged: set[str] = set()

    # ---------------------------------------------------------------- profile
    @property
    def profile(self) -> Profile:
        return self._profile

    def set_profile(self, profile: Profile, templates_dir: Optional[Path] = None) -> None:
        """Apply a new/edited profile; takes effect at the next tick."""
        with self._plock:
            self._pending_profile = (profile, Path(templates_dir) if templates_dir else self.library.folder)
        if not self.is_alive():
            self._apply_pending_profile()

    def _apply_pending_profile(self) -> None:
        with self._plock:
            pending, self._pending_profile = self._pending_profile, None
        if pending:
            self._profile, folder = pending
            self.input.configure(self._profile.safety)
            if folder != self.library.folder:
                self.library = TemplateLibrary(folder)
                self.ctx.library = self.library

    # ---------------------------------------------------------------- control
    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        if self.is_alive():
            return False
        self.control.reset()
        self._errors.clear()
        self._consecutive_failures = 0
        self._reset_timers()
        self.stats.reset()
        self.last_reason = ""
        self._apply_pending_profile()
        self._thread = threading.Thread(target=self._run, name="macro-engine", daemon=True)
        self._thread.start()
        return True

    def pause(self, reason: str = "Paused by user") -> None:
        if self.is_alive() and not self.control.pause_event.is_set():
            self.last_reason = reason
            self.control.request_pause()
            self.input.release_all()
            log.info("%s", reason)

    def resume(self) -> None:
        if self.is_alive() and self.control.pause_event.is_set():
            self.control.clear_pause()

    TOGGLE_DEBOUNCE_S = 0.3

    def toggle_pause(self) -> None:
        # Debounce (wall clock): key auto-repeat or a key delivered twice must not
        # pause and immediately resume.
        now = time.monotonic()
        if now - self._last_toggle < self.TOGGLE_DEBOUNCE_S:
            return
        self._last_toggle = now
        if self.control.pause_event.is_set():
            self.resume()
        else:
            self.pause("Paused by hotkey")

    def stop(self, reason: str = "Stopped by user", join: bool = True) -> None:
        self.last_reason = reason
        self.control.request_stop()
        self.input.release_all()
        if join and self._thread is not None and threading.current_thread() is not self._thread:
            self._thread.join(timeout=5.0)

    def emergency_stop(self) -> None:
        """Hotkey path: halt instantly from any thread and release everything.

        Only sets flags and releases inputs, so it works even if the engine
        thread is busy or has failed."""
        self.control.request_stop()
        self.input.release_all()
        self.last_reason = "EMERGENCY STOP"
        log.warning("EMERGENCY STOP")
        self.events.emit("notify", {"title": "Emergency stop", "message": "The macro was stopped.",
                                    "level": "warning"})

    # ------------------------------------------------------------- reporting
    def _set_status(self, status: EngineStatus) -> None:
        if status != self.status:
            self.status = status
            self.events.emit("status", {"status": status.value, "reason": self.last_reason})

    def _set_state(self, state: GameState) -> None:
        if state != self.state:
            log.debug("state: %s → %s", self.state.value, state.value)
            self.state = state
            self.stats.record_state(state.value)
            self.events.emit("state", {"state": state.value})

    def _emit_stats(self, force: bool = False) -> None:
        now = self.clock.now()
        if force or now - self._last_stats_emit >= 1.0:
            self._last_stats_emit = now
            snap = self.stats.snapshot()
            snap["modules"] = {m.name: m.status_text() for m in self.modules if m.active()}
            self.events.emit("stats", snap)

    def _notify(self, title: str, message: str, level: str = "warning") -> None:
        self.events.emit("notify", {"title": title, "message": message, "level": level})
        if self._profile.general.notifications and level in ("warning", "error"):
            try:
                self.platform.notify(title, message)
            except Exception:  # noqa: BLE001
                log.debug("platform notify failed", exc_info=True)

    def _pause_internal(self, reason: str, notify: bool = True) -> None:
        self.last_reason = reason
        self.control.request_pause()
        self.input.release_all()
        log.warning("Paused: %s", reason)
        if notify:
            self._notify(f"{APP_NAME} paused", reason)

    def _stop_internal(self, reason: str, error: bool = False) -> None:
        self.last_reason = reason
        self.control.request_stop()
        self.input.release_all()
        (log.error if error else log.warning)("Stopping: %s", reason)
        self._notify(f"{APP_NAME} stopped", reason, "error" if error else "warning")
        if error:
            self._set_status(EngineStatus.ERROR)

    def _record_error(self, exc: BaseException) -> None:
        now = self.clock.now()
        self.stats.inc("errors")
        self.stats.record_error(str(exc) or type(exc).__name__)
        self._errors.append(now)
        while self._errors and now - self._errors[0] > 600:
            self._errors.popleft()
        if len(self._errors) > self._profile.safety.max_errors_per_10min:
            self._stop_internal(f"Too many errors ({len(self._errors)} in 10 min). Last: {exc}", error=True)
        else:
            self.clock.wait(1.0, self.control.stop_event)

    # ------------------------------------------------------------------ loop
    def _run(self) -> None:
        try:
            self.stats.session_started()
            for m in self.modules:
                m.reset()
            self.input.rebaseline_cursor()
            self._set_status(EngineStatus.RUNNING)
            log.info("Started (platform: %s; modules: %s)", self.platform.name,
                     ", ".join(m.name for m in self.modules if m.active()) or "none active")
            while not self.control.stop_event.is_set():
                if self.control.pause_event.is_set():
                    if self.status != EngineStatus.PAUSED:
                        self.input.release_all()
                        self.stats.session_paused()
                        self._set_status(EngineStatus.PAUSED)
                        self._emit_stats(force=True)
                    self.control.stop_event.wait(0.05)
                    self._apply_pending_profile()
                    continue
                if self.status == EngineStatus.PAUSED:
                    log.info("Resumed")
                    self.last_reason = ""
                    self.stats.session_started()
                    for m in self.modules:
                        m.restart()
                    self.input.rebaseline_cursor()
                    self._consecutive_failures = 0
                    # Timers that ran before the pause must not fire right after resuming.
                    self._reset_timers()
                    self._set_status(EngineStatus.RUNNING)
                self._apply_pending_profile()
                self._acting = None
                try:
                    hold = self._tick()
                    self._set_status(EngineStatus.WAITING if hold else EngineStatus.RUNNING)
                except StopRequested:
                    pass
                except UserOverride:
                    # The user moved the mouse during a watcher's click: give it back
                    # and hold input; observation carries on.
                    self._user_active_at = self.clock.now()
                    self.stats.inc("skipped_inputs")
                    log.info("You moved the mouse, so the click was cancelled.")
                except InputBlocked as e:
                    log.info("Input skipped: %s", e)
                    self.stats.inc("skipped_inputs")
                    if self._acting is not None:
                        # A module tried to click somewhere it may not (e.g. outside the
                        # window): count it so a bad setting pauses instead of looping.
                        failed, self._acting = self._acting, None
                        try:
                            self._count_failure(failed)
                        except ModuleStuck as stuck:
                            self._pause_internal(stuck.reason, stuck.notify)
                    self.clock.wait(0.5, self.control.halt_event)
                except ModuleStuck as e:
                    self._pause_internal(e.reason, e.notify)
                except PauseRequested as e:
                    self._pause_internal(e.reason, e.notify)
                except PermissionMissing as e:
                    self._stop_internal(str(e), error=True)
                except CaptureUnavailable as e:
                    self._hidden(str(e))
                except PlatformError as e:
                    log.warning("Platform error: %s", e)
                    self._record_error(e)
                except Exception as e:  # noqa: BLE001 - last-resort guard; budgeted
                    log.exception("Unexpected error")
                    self._record_error(e)
                self._emit_stats()
                if self.on_tick:
                    self.on_tick(self)
        finally:
            self.input.release_all()
            self.stats.session_paused()
            self._emit_stats(force=True)
            if self.status != EngineStatus.ERROR:
                self._set_status(EngineStatus.STOPPED)
            log.info("Stopped%s", f": {self.last_reason}" if self.last_reason else "")

    def _hidden(self, reason: str) -> None:
        """Roblox exists but cannot be seen (minimized / covered and not drawable)."""
        now = self.clock.now()
        self._set_state(GameState.MINIMIZED)
        self._set_status(EngineStatus.WAITING)
        if self._hidden_since is None:
            self._hidden_since = now
            log.info("Cannot see Roblox: %s", reason)
        elif not self._hidden_notified and now - self._hidden_since >= 15:
            self._hidden_notified = True
            self._notify("Can't see Roblox", f"Monitoring is waiting because {reason}.", "warning")
        self.clock.wait(1.0, self.control.halt_event)

    def _track_user(self) -> None:
        """Remember when the user last moved the mouse (inputs wait for them)."""
        if not self._profile.safety.mouse_override_enabled:
            return
        try:
            cur = self.platform.cursor_position()
        except Exception:  # noqa: BLE001
            return
        # Distance from an anchor that only moves when the threshold is crossed,
        # so slow, small movements add up instead of slipping under it.
        anchor = self._last_cursor
        if anchor is None:
            self._last_cursor = cur
        elif math.hypot(cur[0] - anchor[0], cur[1] - anchor[1]) > self._profile.safety.mouse_override_px:
            self._last_cursor = cur
            self._user_active_at = self.clock.now()

    def inputs_allowed(self, win: WindowInfo) -> Optional[str]:
        """``None`` if an input action may run now, else the reason it may not."""
        safety = self._profile.safety
        if safety.require_focus and not self.platform.is_frontmost(win):
            return "Roblox is not the active window"
        idle = self.clock.now() - self._user_active_at
        if safety.mouse_override_enabled and idle < safety.user_idle_before_input_s:
            return "you are using the mouse"
        return None

    def _tick(self) -> bool:
        """One observation/action cycle. Returns True when there was nothing to watch."""
        prof = self._profile
        clock = self.clock
        halt = self.control.halt_event
        now = clock.now()
        if prof.safety.max_session_minutes and self.stats.active() >= prof.safety.max_session_minutes * 60:
            self._stop_internal("Session time limit reached.")
            return True

        win = self.platform.find_game_window(prof.general.game_owner_names, prof.general.window_title_bar_pt)
        if win is None:
            self.input.bind_window(None)
            if self.platform.game_minimized(prof.general.game_owner_names):
                self._missing_since = None
                self._hidden("the Roblox window is minimized")
                return True
            self._set_state(GameState.NO_WINDOW)
            if self._missing_since is None:
                self._missing_since = now
                log.warning("Roblox window not found")
            elif now - self._missing_since >= prof.safety.window_missing_grace_s:
                self._stop_internal("Roblox was closed (or its window disappeared), so monitoring stopped.")
            clock.wait(0.5, halt)
            return True
        self._missing_since = None
        if self._hidden_since is not None:
            log.info("Roblox is visible again.")
            self._hidden_since, self._hidden_notified = None, False
        if not win.same_geometry(self._last_window):
            log.info("Roblox window: %.0f×%.0f at (%.0f, %.0f)%s", win.w, win.h, win.x, win.y,
                     " [full screen]" if win.fullscreen else "")
            self._last_window = win
        self.input.bind_window(win)
        self._track_user()

        frame = self.ctx.capture_classify()
        self._last_frame = frame
        gray = cv2.cvtColor(frame.image, cv2.COLOR_BGR2GRAY)
        obs = Observation(clock.now(), win, frame, gray)
        state = self._classify(obs)
        obs.state = state
        if self.state in self.HOLD_STATES and state not in self.HOLD_STATES:
            # Back from a disconnect / loading screen / minimized window: time spent
            # there is not "Range not increasing", so module timers start afresh.
            for m in self.modules:
                if not isinstance(m, DisconnectWatch):
                    m.restart()
        self._set_state(state)

        if state == GameState.LOADING:
            if self._loading_since is None:
                self._loading_since = now
            elif not self._loading_notified and now - self._loading_since >= prof.safety.loading_timeout_s:
                self._loading_notified = True
                self.ctx.save_diagnostic(frame, "loading timeout")
                self._notify("Still loading", f"Roblox has shown a loading or blank screen for over "
                             f"{int(prof.safety.loading_timeout_s)} s.")
            clock.wait(0.5, halt)
            return True
        self._loading_since, self._loading_notified = None, False

        acted = False
        for m in self.modules:
            if not (m.active() and m.wants(obs)):
                continue
            if m.needs_input(obs):
                why = self.inputs_allowed(win)
                if why is not None:
                    key = f"{m.name}:{why}"
                    if key not in self._skip_logged:
                        self._skip_logged.add(key)
                        log.info("%s wants to click, but %s; waiting.", m.name, why)
                    continue
                self._skip_logged.clear()
                # The user has been away from the mouse long enough (checked just
                # above): wherever the cursor rests now is the new baseline, so
                # mouse use from before that is not mistaken for an override.
                self.input.rebaseline_cursor()
            self._acting = m           # cleared on success; read by the InputBlocked handler
            try:
                result = m.act(obs)
            finally:
                # The app's own clicks move the cursor: that is not the user.
                try:
                    self._last_cursor = self.platform.cursor_position()
                except Exception:  # noqa: BLE001
                    pass
            self._acting = None
            if result is True:
                self._consecutive_failures = 0
            elif result is False:
                self._count_failure(m)
            acted = result is not None
            break
        for m in self.modules:
            if m.active():
                m.watchdog(obs)
        clock.wait(0.05 if acted else prof.general.idle_tick_s, halt)
        return False

    def _count_failure(self, m: FeatureModule) -> None:
        self._consecutive_failures += 1
        self.stats.inc("failures")
        if self._consecutive_failures >= self._profile.safety.max_consecutive_failures:
            self.ctx.save_diagnostic(self._last_frame, f"{m.name}: repeated failures")
            n = self._consecutive_failures
            self._consecutive_failures = 0
            raise ModuleStuck(f"{m.name} failed {n} times in a row, so the macro paused. "
                              "Check the rule's image and settings, then press Resume.")

    HOLD_STATES = frozenset({GameState.DISCONNECTED, GameState.LOADING, GameState.MINIMIZED, GameState.NO_WINDOW})

    def _classify(self, obs: Observation) -> GameState:
        for m in self.modules:
            if isinstance(m, DisconnectWatch) and m.active():
                s = m.observe(obs)
                if s is not None:
                    return s
        if is_blank_frame(obs.frame.image):
            return GameState.LOADING
        claims = {}
        for m in self.modules:
            if not isinstance(m, DisconnectWatch) and m.active():
                claims[m] = m.observe(obs)
        found = {s for s in claims.values() if s is not None}
        for s in (GameState.DIALOG, GameState.TRAINING_STALLED, GameState.TRAINING, GameState.RANGE_NOT_VISIBLE):
            if s in found:
                return s
        return GameState.IN_GAME

    # --------------------------------------------------------------- helpers
    def snapshot_frame(self):
        """Latest classification frame (for the GUI preview)."""
        return self._last_frame
