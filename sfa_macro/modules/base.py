"""Feature-module interface and the context modules use to act.

Each game feature lives in its own module with a small contract:

* ``observe(obs)``  – look at the latest frame, optionally claim a GameState.
* ``wants(obs)``    – does this module have something to do right now?
* ``act(obs)``      – do it (may block briefly; must use ``ctx`` for all I/O).
* ``needs_input(obs)`` – whether that action sends mouse/keyboard input.
* ``watchdog(obs)`` – raise :class:`ModuleStuck` if the expected screen has not
  been seen for too long (the "unknown state → pause" rule).

Modules never call the platform's input functions directly; they go through
``ctx.input`` (:class:`~sfa_macro.core.safety.SafeInput`). When the game
changes, a module can be replaced without touching the engine.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

import cv2
import numpy as np

from .. import paths
from ..core.state import GameState, StopRequested
from ..platform.base import Frame, WindowInfo
from ..vision.screen import downscale_frame
from ..vision.templates import TemplateLibrary, TemplateMatcher

if TYPE_CHECKING:  # pragma: no cover
    from ..config import Profile
    from ..core.events import EventBus
    from ..core.safety import Control, SafeInput
    from ..core.stats import SessionStats
    from ..platform.base import Platform

log = logging.getLogger(__name__)


@dataclass
class Observation:
    t: float
    window: WindowInfo
    frame: Frame                     # whole window, downscaled for classification
    gray: np.ndarray
    state: GameState = GameState.IN_GAME
    notes: dict = field(default_factory=dict)


class ModuleContext:
    def __init__(self, platform: "Platform", clock, input_: "SafeInput", control: "Control",
                 stats: "SessionStats", events: "EventBus", profile_getter: Callable[[], "Profile"],
                 library: TemplateLibrary):
        self.platform = platform
        self.clock = clock
        self.input = input_
        self.control = control
        self.stats = stats
        self.events = events
        self._profile_getter = profile_getter
        self.library = library
        self.matcher = TemplateMatcher()

    @property
    def profile(self) -> "Profile":
        return self._profile_getter()

    @property
    def window(self) -> Optional[WindowInfo]:
        return self.input.window

    def checkpoint(self) -> None:
        self.input.checkpoint()

    def wait(self, seconds: float) -> None:
        if self.clock.wait(seconds, self.control.halt_event):
            raise StopRequested()

    def capture(self, rect_pt=None) -> Frame:
        self.checkpoint()
        win = self.window
        if win is None:
            raise StopRequested()
        frame = self.platform.capture(win, rect_pt)
        self.stats.inc("captures")
        self.stats.record_capture()
        return frame

    def capture_classify(self) -> Frame:
        return downscale_frame(self.capture(), self.profile.general.classify_max_width)

    def notify(self, title: str, message: str, level: str = "info") -> None:
        self.events.emit("notify", {"title": title, "message": message, "level": level})
        if self.profile.general.notifications and level in ("warning", "error"):
            self.platform.notify(title, message)

    def save_diagnostic(self, frame: Optional[Frame], reason: str, keep: int = 50) -> Optional[Path]:
        if frame is None or not self.profile.general.save_diagnostic_screenshots:
            return None
        try:
            d = paths.diagnostics_dir()
            stamp = time.strftime("%Y%m%d-%H%M%S")
            base = d / f"{stamp}-{int(time.time() * 1000) % 1000:03d}"
            cv2.imwrite(str(base.with_suffix(".png")), frame.image)
            meta = {"reason": reason, "window": frame.window.__dict__, "scale": frame.scale,
                    "downscale": frame.downscale, "platform": self.platform.describe()}
            base.with_suffix(".json").write_text(json.dumps(meta, indent=2, default=str), "utf-8")
            files = sorted(d.glob("*.png"))
            for old in files[:-keep]:
                old.unlink(missing_ok=True)
                old.with_suffix(".json").unlink(missing_ok=True)
            return base.with_suffix(".png")
        except Exception:  # noqa: BLE001
            log.exception("could not save diagnostic screenshot")
            return None


class FeatureModule:
    name = "module"
    priority = 100          # lower runs first

    def __init__(self, ctx: ModuleContext):
        self.ctx = ctx
        self.log = logging.getLogger(f"sfa_macro.{self.__class__.__name__}")

    def active(self) -> bool:
        return True

    def reset(self) -> None:
        """Called when the macro starts: forget everything from earlier sessions."""

    def restart(self) -> None:
        """Called on resume and when Roblox regains focus.

        Restarts timers but keeps what was learned (cooldowns, readings), so
        alt-tabbing does not re-trigger notifications or re-click
        anything. Modules without learned state can rely on the default.
        """
        self.reset()

    def observe(self, obs: Observation) -> Optional[GameState]:
        return None

    def wants(self, obs: Observation) -> bool:
        return False

    def needs_input(self, obs: Observation) -> bool:
        """Will :meth:`act` send mouse/keyboard input? Such actions only run while
        Roblox is the active window and the user is not using the mouse."""
        return False

    def act(self, obs: Observation) -> Optional[bool]:
        """Return True on success, False on a failed attempt, None if nothing was done."""
        return None

    def watchdog(self, obs: Observation) -> None:
        pass

    def status_text(self) -> str:
        return ""
