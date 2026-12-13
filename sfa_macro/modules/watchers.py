"""Watchers: user-defined "when you see X, do Y" rules.

The user captures an image of something on their own screen (for example a
"NEW DUMMY UNLOCKED!" banner or a pop-up's close button) and picks a response:
notify me, play a sound, pause, or click it. Clicking is the only response that
sends input, so it is the only one that waits for Roblox to be the active
window and for the user to leave the mouse alone (see the engine). Each rule
has a confidence threshold, a cooldown, an hourly cap and an optional search
region, so a rule can never turn into uncontrolled clicking.
"""
from __future__ import annotations

import math
from collections import deque
from typing import Optional

from ..config import WatcherRule
from ..core.state import GameState, PauseRequested
from ..platform.base import Frame
from ..vision.templates import Match, to_gray
from .base import FeatureModule, Observation


class Watchers(FeatureModule):
    name = "Watchers"
    priority = 20

    def active(self) -> bool:
        w = self.ctx.profile.watchers
        return w.enabled and any(r.enabled and r.template.is_set() for r in w.rules)

    def reset(self) -> None:
        self.last_fire: dict[str, float] = {}     # survives restart(): cooldowns are per session
        self.fired: dict[str, deque] = {}         # action times per rule, for the hourly cap
        self.restart()

    def restart(self) -> None:
        self.last_check: dict[str, float] = {}
        self.pending: list[tuple[WatcherRule, Match, Frame]] = []

    def _rules(self) -> list[WatcherRule]:
        return [r for r in self.ctx.profile.watchers.rules if r.enabled and r.template.is_set()]

    def find(self, rule: WatcherRule, frame: Frame, gray=None) -> Optional[Match]:
        tpl = self.ctx.library.load(rule.template)
        if tpl is None:
            return None
        search = None
        if not rule.search_whole_window and rule.template.region is not None:
            search = rule.template.region.expanded(0.5)
        return self.ctx.matcher.find(frame, tpl, rule.template, search, rule.threshold,
                                     gray=gray if gray is not None else to_gray(frame.image))

    def observe(self, obs: Observation) -> Optional[GameState]:
        if not self.active():
            self.pending = []
            return None
        self.pending = []
        for rule in self._rules():
            if obs.t - self.last_check.get(rule.name, -math.inf) < rule.check_interval_s:
                continue
            self.last_check[rule.name] = obs.t
            if obs.t - self.last_fire.get(rule.name, -math.inf) < rule.cooldown_s:
                continue
            times = self.fired.setdefault(rule.name, deque())
            while times and obs.t - times[0] > 3600:
                times.popleft()
            if len(times) >= rule.max_actions_per_hour:
                continue
            m = self.find(rule, obs.frame, obs.gray)
            if m is not None:
                self.ctx.stats.inc("watcher_matches")
                self.pending.append((rule, m, obs.frame))
        return GameState.DIALOG if self.pending else None

    def wants(self, obs: Observation) -> bool:
        return bool(self.pending)

    def needs_input(self, obs: Observation) -> bool:
        return bool(self.pending) and self.pending[0][0].action == "click"

    def act(self, obs: Observation) -> Optional[bool]:
        if not self.pending:
            return None
        rule, match, frame = self.pending.pop(0)
        ctx = self.ctx
        if rule.action == "click":
            # Click first: if it is held back (the user moved the mouse), the
            # rule's cooldown and hourly allowance are not used up.
            sx, sy = frame.to_screen_point(*match.center)
            ctx.input.click_at(sx, sy)
        ctx.stats.inc("watcher_actions")
        now = ctx.clock.now()
        self.last_fire[rule.name] = now
        self.fired.setdefault(rule.name, deque()).append(now)
        self.log.info("Watcher '%s' matched (score %.2f) → %s", rule.name, match.score, rule.action)
        if rule.action == "notify":
            ctx.stats.inc("notifications")
            ctx.notify("Watcher", f"Seen on screen: {rule.name}", "warning")
            return True
        if rule.action == "sound":
            ctx.events.emit("sound", {"kind": "alert"})
            ctx.notify("Watcher", f"Seen on screen: {rule.name}", "info")
            return True
        if rule.action == "pause":
            raise PauseRequested(f"Watcher '{rule.name}' matched — paused as configured.")
        end = ctx.clock.now() + 2.5
        while ctx.clock.now() < end:
            ctx.wait(0.25)
            if self.find(rule, ctx.capture_classify()) is None:
                return True
        self.log.warning("Watcher '%s': target still visible after clicking.", rule.name)
        return False
