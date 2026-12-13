"""Training Monitor: watches the Range bar while the game trains you.

In Snipe For Animals your avatar keeps shooting the practice dummy by itself
once you sit at the training table, until you press LEAVE or Roblox
disconnects you (confirmed by the player; RESEARCH.md §4). So this module
never sends input. It:

* reads Range and the next area's gate from the bar (OCR, or the bar fill);
* measures how fast Range is rising and estimates the time to the gate from
  that measurement;
* notifies you when a gate is reached / a new area unlocks, when your own
  target Range is reached, when Range stops increasing, and when the bar
  disappears (you left the table, a menu covers it, or the UI changed).

Readings are checked before they are believed: Range never goes down, so a
lower value, or an implausible jump, has to be read twice in a row.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Optional

from ..config import Region
from ..core.state import GameState, PauseRequested
from ..platform.base import Frame
from ..vision.rangebar import (RangeReading, bar_fill_fraction, crop_extent, format_range, learn_bar_extent,
                               prepare_for_ocr, read_from_ocr)
from .base import FeatureModule, Observation


@dataclass
class Sample:
    t: float
    reading: RangeReading


def crop_region(frame: Frame, region: Region):
    x, y, w, h = region.to_pixels(frame.width, frame.height)
    return frame.image[y:y + h, x:x + w]


class RangeMonitor(FeatureModule):
    name = "Training Monitor"
    priority = 50

    def active(self) -> bool:
        rc = self.ctx.profile.range
        return rc.enabled and rc.region is not None and rc.region.is_valid()

    # ------------------------------------------------------------- lifecycle
    def reset(self) -> None:
        self.first: Optional[Sample] = None          # first accepted reading this session
        self.last: Optional[Sample] = None           # last accepted reading
        self.last_change_t: Optional[float] = None
        self.gaps: deque[float] = deque(maxlen=30)    # recent normal gaps between changes
        self.changes: deque[Sample] = deque(maxlen=2000)
        self.candidate: Optional[Sample] = None      # a surprising reading waiting for confirmation
        self.unreadable_since_change = False         # a gap that spans unreadable time is not "normal"
        self.notified_gates: set[float] = set()
        self.target_notified = False
        self.size_warned = False
        self.recent_ok: deque[bool] = deque(maxlen=50)
        self.extent_samples: deque[tuple[float, float]] = deque(maxlen=7)   # learned while OCR works
        self._last_crop = None
        self.bar_gate: Optional[tuple[float, str]] = None   # (gate, area) last read by OCR
        self.pending_drops: list[RangeReading] = []
        self.restart()

    def bar_extent(self) -> Optional[tuple[float, float]]:
        """Where the bar lies inside the region: calibrated, or learned from OCR frames."""
        rc = self.ctx.profile.range
        if rc.bar_extent:
            return rc.bar_extent[0], rc.bar_extent[1]
        if len(self.extent_samples) >= 3:
            xs0 = sorted(e[0] for e in self.extent_samples)
            xs1 = sorted(e[1] for e in self.extent_samples)
            return xs0[len(xs0) // 2], xs1[len(xs1) // 2]
        return None

    def restart(self) -> None:
        self.next_sample = -math.inf
        self.last_ok_t: Optional[float] = None
        self.started_t: Optional[float] = None
        self.stalled = False
        self.lost = False
        self.state: Optional[GameState] = None
        # A pause or focus change is not a stall: measure gaps from now on.
        if self.last is not None:
            self.last_change_t = None

    # --------------------------------------------------------------- reading
    def read(self, frame: Frame) -> Optional[RangeReading]:
        """One reading from a full-resolution frame of the whole window (or ``None``)."""
        return self.read_crop(crop_region(frame, self.ctx.profile.range.region))

    def read_crop(self, crop) -> Optional[RangeReading]:
        """One reading from an image of just the calibrated bar area."""
        rc = self.ctx.profile.range
        if crop is None or crop.size == 0:
            return None
        platform = self.ctx.platform
        self._last_crop = crop
        if rc.reader in ("auto", "ocr") and platform.supports_ocr:
            for img in prepare_for_ocr(crop):
                r = read_from_ocr(platform.ocr(img))
                if r is not None:
                    return r
        extent = self.bar_extent()
        if rc.reader in ("auto", "bar") and rc.fill_color and extent is not None:
            f = bar_fill_fraction(crop_extent(crop, extent), rc.fill_color, rc.fill_tolerance)
            if f is not None:
                # Scaled to the gate OCR last read; after an area change
                # without OCR, only the fraction is known (gate = 1).
                gate, area = self.bar_gate or (1.0, "")
                step = 1.0 / max(crop.shape[1], 1)
                return RangeReading(f * gate, gate, area, f"{f:.1%} of bar", step * gate, "bar")
        return None

    def _consistent(self, prev: Sample, r: RangeReading, t: float) -> bool:
        """Is *r*, read at *t*, a believable successor of the sample *prev*?

        Range never goes down and gates only go up. Range also cannot leap: an
        increase beyond half the current value plus 20 display steps (plus four
        times the measured rate for the time elapsed) looks like a misread digit
        or a lost decimal point. A new gate is believable only once the Range
        has (nearly) reached the old one."""
        p = prev.reading
        if r.source != p.source:
            return True
        tol = max(r.step, p.step)
        rate = self.rate_per_min()
        limit = p.current * 1.5 + 20 * tol + (4 * rate / 60 * max(0.0, t - prev.t) if rate and rate > 0 else 0)
        if r.current < p.current - tol or r.current > limit:
            return False
        if r.gate == p.gate:
            return True
        return r.gate > p.gate and r.current >= p.gate * 0.97

    def _same(self, a: RangeReading, b: RangeReading) -> bool:
        tol = max(a.step, b.step)
        return a.gate == b.gate and abs(a.current - b.current) <= tol

    # --------------------------------------------------------------- observe
    def observe(self, obs: Observation) -> Optional[GameState]:
        if not self.active():
            return None
        rc = self.ctx.profile.range
        if self.started_t is None:
            self.started_t = obs.t
        if obs.t >= self.next_sample:
            self.next_sample = obs.t + rc.sample_interval_s
            self._check_window_size(obs)
            # Small text needs full resolution: capture just the bar's area.
            reading = self.read_crop(self._capture_region(obs).image)
            self.recent_ok.append(reading is not None)
            if reading is None:
                self.ctx.stats.inc("readings_failed")
                self.unreadable_since_change = True
            else:
                self.ctx.stats.inc("readings_ok")
                self._accept(obs.t, reading)
        self.state = self._evaluate(obs.t)
        self._publish(obs.t)
        return self.state

    def _capture_region(self, obs: Observation) -> Frame:
        win = obs.window
        r = self.ctx.profile.range.region.clamped()
        return self.ctx.capture((r.x * win.w, r.y * win.h, r.w * win.w, r.h * win.h))

    def _check_window_size(self, obs: Observation) -> None:
        rc = self.ctx.profile.range
        if self.size_warned or not rc.calib_width or not rc.calib_height:
            return
        ar_now = obs.window.w / max(obs.window.h, 1)
        ar_cal = rc.calib_width / max(rc.calib_height, 1)
        if abs(ar_now - ar_cal) / ar_cal > 0.12:
            self.size_warned = True
            self.log.warning("The Roblox window's shape changed since calibration (%dx%d → %.0fx%.0f).",
                             rc.calib_width, rc.calib_height, obs.window.w, obs.window.h)
            self.ctx.notify("Window size changed",
                            "Roblox's window shape changed since you calibrated. If the Range stops being "
                            "read, run calibration again.", "info")

    def _bar_emptied(self, r: RangeReading) -> bool:
        """With the bar reader, a full bar that suddenly empties means a gate
        was passed (the fill restarts against the next, unknown, gate)."""
        if r.source != "bar" or self.last is None or self.last.reading.source != "bar":
            return False
        prev = self.last.reading
        return prev.fraction >= 0.85 and r.fraction <= prev.fraction - 0.4

    def _accept(self, t: float, r: RangeReading) -> None:
        if self._bar_emptied(r):
            # Believed after three readings in a row that agree and do not go
            # down (a menu over part of the bar must not count as a new area).
            d = self.pending_drops
            if d and not (d[-1].fraction - 0.02 <= r.fraction <= d[-1].fraction + 0.1):
                d.clear()
            d.append(r)
            if len(d) < 3:
                self.unreadable_since_change = True
                return
            d.clear()
            old = self.last.reading
            self.bar_gate = None
            r = RangeReading(r.fraction, 1.0, "", r.text, r.step / max(r.gate, 1e-9), "bar")
            self._gate_passed(old, r)
            self.last = None                      # fresh scale: start the series again
            self.first = None
            self.candidate = None
        else:
            self.pending_drops.clear()
        if self.last is not None and not self._consistent(self.last, r, t):
            if self.candidate is not None and self._consistent(self.candidate, r, t):
                # Two readings agree with each other but not with the old value:
                # the old value was the misread (or Range really jumped).
                self.log.info("Range reading %s confirmed by the next reading; accepting it.", r.text)
                self.candidate = None
            else:
                self.candidate = Sample(t, r)
                self.unreadable_since_change = True
                self.log.debug("Unexpected Range reading %r (last %r); waiting for confirmation.",
                               r.text, self.last.reading.text)
                return
        self.candidate = None
        self.last_ok_t = t
        rc = self.ctx.profile.range
        if r.source == "ocr":
            self.bar_gate = (r.gate, r.area)
        if r.source == "ocr" and rc.fill_color and not rc.bar_extent and self._last_crop is not None:
            ext = learn_bar_extent(self._last_crop, rc.fill_color, rc.fill_tolerance, r.fraction)
            if ext is not None:
                self.extent_samples.append(ext)
        prev = self.last
        sample = Sample(t, r)
        if self.first is None or (prev is not None and r.source != prev.reading.source):
            self.first = sample
        if prev is None:
            self.last = sample
            self.last_change_t = t
            self.changes.append(sample)
            self.log.info("Range: %s / %s%s", format_range(r.current), format_range(r.gate),
                          f" ({r.area})" if r.area else "")
            return
        p = prev.reading
        if r.gate > p.gate and r.current >= p.gate * 0.97:
            self._gate_passed(p, r)
        changed = not self._same(p, r)
        self.last = sample
        if changed:
            if self.last_change_t is not None and not self.unreadable_since_change:
                self.gaps.append(t - self.last_change_t)
            self.unreadable_since_change = False
            self.last_change_t = t
            self.changes.append(sample)
            if self.stalled:
                self.stalled = False
                self.log.info("Range is increasing again.")
                self.ctx.notify("Training resumed", f"Range is increasing again ({format_range(r.current)}).",
                                "info")
        elif self.last_change_t is None:
            self.last_change_t = t
        self._check_targets(r)

    def _gate_passed(self, old: RangeReading, new: RangeReading) -> None:
        self.ctx.stats.inc("gates")
        self.changes.clear()          # the rate restarts against the new gate
        area = old.area or "the next area"
        nxt = (f"The next gate is {format_range(new.gate)}." if new.gate > 1 else
               "The next gate is not known (text recognition is not reading the bar).")
        self.log.warning("Gate passed: %s unlocked. %s", area, nxt)
        if self.ctx.profile.range.notify_gate:
            reached = f"Your Range reached {format_range(old.gate)}" if old.gate > 1 else "The Range bar filled up"
            self._alert("New area unlocked", f"{reached}: {area} is unlocked. {nxt}")

    def _check_targets(self, r: RangeReading) -> None:
        rc = self.ctx.profile.range
        if rc.notify_gate and r.source == "ocr" and r.current >= r.gate and r.gate not in self.notified_gates:
            self.notified_gates.add(r.gate)
            area = r.area or "the next area"
            self._alert("Range gate reached", f"Range {format_range(r.current)} has reached the gate "
                        f"({format_range(r.gate)}) for {area}.")
        if rc.target_range > 0 and not self.target_notified and r.source == "ocr" and r.current >= rc.target_range:
            self.target_notified = True
            self._alert("Target Range reached", f"Range is {format_range(r.current)}, which reaches your target "
                        f"of {format_range(rc.target_range)}.")

    def _alert(self, title: str, message: str) -> None:
        self.ctx.stats.inc("notifications")
        self.ctx.notify(title, message, "warning")
        self.ctx.events.emit("sound", {"kind": "alert"})

    # -------------------------------------------------------------- evaluate
    def stall_threshold(self) -> float:
        rc = self.ctx.profile.range
        if not self.gaps:
            # No normal gap seen yet: the display may only change every few minutes
            # when the Range is large, so wait longer before calling it a stall.
            return rc.stall_after_s * 3
        # Recent gaps only, and never more than ten times the configured minimum.
        return min(max(rc.stall_after_s, rc.stall_gap_factor * max(self.gaps)), rc.stall_after_s * 10)

    def _evaluate(self, t: float) -> GameState:
        rc = self.ctx.profile.range
        since_ok = t - (self.last_ok_t if self.last_ok_t is not None else self.started_t)
        if since_ok >= rc.lost_after_s:
            if not self.lost:
                self.lost = True
                self.log.warning("The Range bar has not been readable for %.0f s.", since_ok)
                self.ctx.stats.inc("notifications")
                self.ctx.notify("Range bar not visible",
                                "The Range bar could not be read. Are you still at the practice table? If the "
                                "game's interface changed, run calibration again.", "warning")
            return GameState.RANGE_NOT_VISIBLE
        if self.last_ok_t is not None:
            if self.lost:
                self.lost = False
                self.log.info("The Range bar is readable again.")
        if self.last is None:
            return GameState.RANGE_NOT_VISIBLE
        quiet = t - (self.last_change_t if self.last_change_t is not None else t)
        if quiet >= self.stall_threshold():
            if not self.stalled:
                self.stalled = True
                self.ctx.stats.inc("stalls")
                mins = quiet / 60
                self.log.warning("Range has not increased for %.1f min.", mins)
                if rc.notify_stall:
                    self._alert("Training seems to have stopped",
                                f"Range has stayed at {format_range(self.last.reading.current)} for "
                                f"{mins:.0f} min. Check that you are still seated at the practice table.")
                if rc.pause_on_stall:
                    raise PauseRequested("Range stopped increasing, so the macro paused as configured.")
            return GameState.TRAINING_STALLED
        return GameState.TRAINING

    # ----------------------------------------------------------- statistics
    def rate_per_min(self) -> Optional[float]:
        """Measured Range gain per minute over the configured window, or ``None``."""
        if len(self.changes) < 2:
            return None
        window = self.ctx.profile.range.rate_window_s
        last = self.changes[-1]
        pts = [s for s in self.changes if last.t - s.t <= window and s.reading.gate == last.reading.gate]
        if len(pts) < 2:
            return None
        span = pts[-1].t - pts[0].t
        if span < 20:
            return None
        return (pts[-1].reading.current - pts[0].reading.current) / span * 60.0

    def _publish(self, t: float) -> None:
        r = self.last.reading if self.last else None
        rate = self.rate_per_min()
        eta = None
        if r is not None and rate and rate > 0 and r.gate > r.current:
            eta = (r.gate - r.current) / rate * 60.0          # same units as the rate (Range or bar fraction)
        gained = None
        if r is not None and self.first is not None and r.source == "ocr" == self.first.reading.source:
            # The bar shows total Range (it keeps rising past each gate), so the
            # gain is simply the difference, across gates too.
            gained = max(0.0, r.current - self.first.reading.current)
        ok = list(self.recent_ok)
        self.ctx.stats.set_info("range", {
            "current": r.current if r else None,
            "gate": r.gate if r else None,
            "fraction": r.fraction if r else None,
            "area": r.area if r else "",
            "source": r.source if r else "",
            "text": r.text if r else "",
            "gained": gained,
            "rate_per_min": rate if (r is None or r.gate > 1) else None,
            "fraction_per_min": (rate / r.gate) if (rate is not None and r is not None and r.gate > 0) else None,
            "estimated": bool(r is not None and r.source == "bar"),
            "eta_s": eta,
            "quiet_s": (t - self.last_change_t) if self.last_change_t is not None else None,
            "stall_threshold_s": self.stall_threshold(),
            "read_success": (sum(ok) / len(ok)) if ok else None,
        })

    def status_text(self) -> str:
        if self.last is None:
            return "waiting for the Range bar"
        r = self.last.reading
        if r.source == "bar" and r.gate <= 1:
            return f"Range bar {r.fraction:.1%} full"
        approx = "≈ " if r.source == "bar" else ""
        return f"Range {approx}{format_range(r.current)} / {format_range(r.gate)}"

