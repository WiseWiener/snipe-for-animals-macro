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
        # A surprising reading that does not fit the accepted series starts a
        # "candidate" series. It replaces the accepted one only once it has held
        # on its own for CONFIRM_S, or clearly outnumbers it (see _candidate_wins).
        # Real OCR can misread the same digit for several readings in a row
        # (seen in the real game: "288M" read as "488M" in 5–10 s stretches).
        self.candidate: Optional[Sample] = None      # latest reading of the candidate series
        # first candidate reading since the accepted series was last seen
        self.candidate_run_start: Optional[float] = None
        self.candidate_run_n = 0
        self.candidate_times: deque[float] = deque(maxlen=400)
        self.support_times: deque[float] = deque(maxlen=400)   # readings that fitted the accepted series
        self.conflict_saves = 0
        self._next_conflict_save = -math.inf
        self._last_region_frame: Optional[Frame] = None
        self._variant_texts: list[str] = []
        self._now: Optional[float] = None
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

    def _fits(self, r: RangeReading) -> bool:
        """Does *r* continue the accepted series (or is there none yet)?"""
        if self.last is None:
            return True
        t = self._now if self._now is not None else self.last.t
        return self._consistent(self.last, r, t)

    def read_crop(self, crop) -> Optional[RangeReading]:
        """One reading from an image of just the calibrated bar area.

        OCR is tried on each prepared image in turn. The first reading that
        fits the accepted series is used. If none fits, the first reading is
        returned (and _accept decides whether to believe it), so a digit that
        one image version misreads can be read correctly from the other."""
        rc = self.ctx.profile.range
        if crop is None or crop.size == 0:
            return None
        platform = self.ctx.platform
        self._last_crop = crop
        self._variant_texts = []
        if rc.reader in ("auto", "ocr") and platform.supports_ocr:
            first: Optional[RangeReading] = None
            for img in prepare_for_ocr(crop):
                r = read_from_ocr(platform.ocr(img))
                self._variant_texts.append(r.text if r is not None else "-")
                if r is None:
                    continue
                if self._fits(r):
                    if first is not None and not self._same(first, r):
                        self.ctx.stats.inc("readings_corrected")
                        self.log.debug("OCR read %r from one image and %r from another; using %r.",
                                       first.text, r.text, r.text)
                    return r
                if first is None:
                    first = r
            if first is not None:
                return first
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

        Range never goes down and gates only go up. Range also cannot leap.
        Once the rate is measured, an increase of more than four times what
        that rate gives for the time elapsed (plus 20 display steps) looks like
        a misread digit. Before that, the limit is half the current value plus
        20 display steps (a lost decimal point). A misread that keeps
        appearing still wins after a while (_candidate_wins), so a real jump,
        such as a boost, is accepted late rather than never. A new gate is
        believable only once the Range has (nearly) reached the old one."""
        p = prev.reading
        if r.source != p.source:
            return True
        tol = max(r.step, p.step)
        rate = self.rate_per_min()
        if rate and rate > 0:
            limit = p.current + 20 * tol + 4 * rate / 60 * max(0.0, t - prev.t)
        else:
            limit = p.current * 1.5 + 20 * tol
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
            self._now = obs.t
            frame = self._capture_region(obs)
            self._last_region_frame = frame
            reading = self.read_crop(frame.image)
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
            self._clear_candidate()
            self.support_times.clear()
        else:
            self.pending_drops.clear()
        if self.last is not None and not self._consistent(self.last, r, t):
            if self.candidate is not None and self._consistent(self.candidate, r, t):
                self.candidate = Sample(t, r)
            else:
                # A new candidate series (a different misread replaces the old one).
                self._clear_candidate()
                self.candidate = Sample(t, r)
                self.log.info("Range reading %s does not fit %s; ignoring it unless it keeps appearing.",
                              r.text, self.last.reading.text)
                self._save_conflict(r)
            self.candidate_times.append(t)
            if self.candidate_run_start is None:
                self.candidate_run_start, self.candidate_run_n = t, 0
            self.candidate_run_n += 1
            self.ctx.stats.inc("readings_rejected")
            if not self._candidate_wins(t):
                self.unreadable_since_change = True
                return
            # The candidate held: the accepted series was the misread, or Range really jumped.
            self.log.info("Range reading %s kept appearing (%d readings over %.0f s); accepting it.",
                          r.text, self.candidate_run_n, t - self.candidate_run_start)
            self.support_times = deque(self.candidate_times, maxlen=self.support_times.maxlen)
            self._clear_candidate()
            self.changes.clear()                  # the rate restarts from the corrected series
            self.unreadable_since_change = True   # the gap to this reading is not a normal one
            if self.first is not None and self.first.reading.current > r.current:
                self.first = None                 # the session started on the misread
        else:
            self.support_times.append(t)
            # The accepted series was seen again: a candidate must start a new
            # uninterrupted run (its earlier readings still count for the majority).
            self.candidate_run_start, self.candidate_run_n = None, 0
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

    CONFIRM_S = 20.0          # a candidate must hold this long without the accepted series
    CONFIRM_N = 3             # ...over at least this many readings
    MAJORITY_WINDOW_S = 120.0
    MAJORITY_MIN = 6
    MAJORITY_RATIO = 1.5

    def _clear_candidate(self) -> None:
        self.candidate = None
        self.candidate_run_start, self.candidate_run_n = None, 0
        self.candidate_times.clear()

    def _candidate_wins(self, t: float) -> bool:
        """Should the candidate series replace the accepted one?

        Either it held on its own (the accepted series not seen at all) for
        CONFIRM_S over CONFIRM_N readings, or, when the two keep alternating,
        it was read clearly more often in the last MAJORITY_WINDOW_S."""
        if (self.candidate_run_start is not None and self.candidate_run_n >= self.CONFIRM_N
                and t - self.candidate_run_start >= self.CONFIRM_S):
            return True
        since = t - self.MAJORITY_WINDOW_S
        n_c = sum(1 for x in self.candidate_times if x >= since)
        n_s = sum(1 for x in self.support_times if x >= since)
        return n_c >= self.MAJORITY_MIN and n_c >= self.MAJORITY_RATIO * n_s

    def _save_conflict(self, r: RangeReading) -> None:
        """Keep the bar image of a reading that did not fit, for diagnostics
        (at most one a minute and ten per session; local files only)."""
        frame = self._last_region_frame
        t = self._now if self._now is not None else 0.0
        if frame is None or self.conflict_saves >= 10 or t < self._next_conflict_save:
            return
        if not self.ctx.profile.general.save_diagnostic_screenshots:
            return
        self._next_conflict_save = t + 60.0
        self.conflict_saves += 1
        reason = (f"Range reading did not fit: read {r.text!r}, accepted "
                  f"{self.last.reading.text if self.last else None!r}; "
                  f"OCR per image version: {self._variant_texts}")
        self.ctx.save_diagnostic(frame, reason)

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

