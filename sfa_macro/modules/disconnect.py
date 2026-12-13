"""Disconnect watch.

Detects Roblox's disconnect / kick message with Windows' on-device text
recognition (or an image you captured, when OCR is unavailable) and tells you.
It never clicks "Reconnect": rejoining after an idle kick would work around
Roblox's idle system, so recovery is left to you. When the message goes away
(you reconnected), monitoring simply continues once the Range bar is back.
"""
from __future__ import annotations

import math
from typing import Optional

from ..core.state import GameState
from ..platform.base import Frame
from ..vision.templates import to_gray
from .base import FeatureModule, Observation


CENTER = (0.25, 0.25, 0.75, 0.75)    # x0, y0, x1, y1 as window fractions


class DisconnectWatch(FeatureModule):
    name = "Disconnect Watch"
    priority = 10

    def active(self) -> bool:
        cfg = self.ctx.profile.disconnect
        return cfg.enabled and (self.ctx.platform.supports_ocr or cfg.template.is_set())

    def reset(self) -> None:
        self.last_check = -math.inf
        self.detected = False
        self.idle_kick = False
        self.since: Optional[float] = None

    def restart(self) -> None:
        self.last_check = -math.inf

    def detect(self, frame: Frame) -> tuple[bool, bool]:
        """(disconnect message shown, it mentions being idle)."""
        cfg = self.ctx.profile.disconnect
        if self.ctx.platform.supports_ocr:
            text = " ".join(r.text.lower() for r in self.ctx.platform.ocr(frame.image))
            if not any(kw.lower() in text for kw in cfg.keywords):
                return False, False
            return True, any(kw.lower() in text for kw in cfg.idle_keywords)
        tpl = self.ctx.library.load(cfg.template)
        if tpl is None:
            return False, False
        m = self.ctx.matcher.find(frame, tpl, cfg.template, None, cfg.template_threshold,
                                  gray=to_gray(frame.image))
        return m is not None, False

    def observe(self, obs: Observation) -> Optional[GameState]:
        if not self.active():
            return None
        cfg = self.ctx.profile.disconnect
        if obs.t - self.last_check < cfg.check_interval_s:
            return GameState.DISCONNECTED if self.detected else None
        self.last_check = obs.t
        # Text recognition needs full resolution (the classification frame is
        # shrunk). Only the middle of the window is read: Roblox shows its
        # disconnect box there, while chat (where players may type "reconnect")
        # sits in a corner.
        if self.ctx.platform.supports_ocr:
            w = obs.window
            x0, y0, x1, y1 = CENTER
            frame = self.ctx.capture((x0 * w.w, y0 * w.h, (x1 - x0) * w.w, (y1 - y0) * w.h))
        else:
            frame = obs.frame
        found, idle = self.detect(frame)
        if found and not self.detected:
            self.detected, self.idle_kick, self.since = True, idle, obs.t
            self.ctx.stats.inc("disconnects")
            self.ctx.stats.inc("notifications")
            self.ctx.save_diagnostic(frame, "disconnect message")
            if idle:
                msg = ("Roblox disconnected you for being idle. The macro does not prevent or work around "
                       "Roblox's idle kick. Rejoin yourself when you are back.")
            else:
                msg = "Roblox shows a disconnect message. Reconnect yourself, then sit at the practice table again."
            self.log.warning("Disconnect message detected%s.", " (idle kick)" if idle else "")
            self.ctx.notify("Roblox disconnected", msg, "error")
            self.ctx.events.emit("sound", {"kind": "alert"})
        elif not found and self.detected:
            self.detected = False
            self.log.info("The disconnect message is gone; watching the game again.")
        return GameState.DISCONNECTED if self.detected else None

    def status_text(self) -> str:
        return "disconnected" if self.detected else ""
