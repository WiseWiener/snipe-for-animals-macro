"""Calibration logic (no GUI code, so it is unit-testable).

* Automatic Range-bar calibration: Windows OCR reads the top part of the Roblox
  window and looks for a line shaped like ``351 / 750`` (optionally with an
  area name); the bar's area is stored as fractions of the window.
* Manual calibration: the user draws a rectangle around the bar on a
  screenshot; it is tested immediately.
* Fill-colour sampling (the user clicks the bar's filled part) for the
  bar-fill reader, and template capture for
  watcher rules / the disconnect fallback.
* A detection report that runs every recogniser once **without sending any
  input** ("Test detection").
"""
from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from .config import Profile, Region, TemplateRef
from .platform.base import Frame, Platform, PlatformError
from .vision.rangebar import (RangeReading, bar_fill_fraction, bar_region_around_text, crop_extent, locate_range_text,
                              prepare_for_ocr, read_from_ocr)
from .vision.screen import downscale_frame
from .vision.templates import TemplateLibrary

log = logging.getLogger(__name__)

AUTO_SEARCH_TOP = 0.35      # the bar is "across the top of the screen" (RESEARCH.md §4)


class CalibrationError(Exception):
    pass


def find_window(platform: Platform, profile: Profile):
    win = platform.find_game_window(profile.general.game_owner_names, profile.general.window_title_bar_pt)
    if win is None:
        raise CalibrationError("Roblox window not found. Open Snipe For Animals first (windowed or full screen).")
    return win


def capture_full(platform: Platform, profile: Profile) -> Frame:
    return platform.capture(find_window(platform, profile))


def region_template_ref(frame: Frame, region: Region, file: str) -> TemplateRef:
    win_px_w = int(round(frame.window.w * frame.px_per_pt))
    win_px_h = int(round(frame.window.h * frame.px_per_pt))
    return TemplateRef(file=file, calib_width=win_px_w, calib_height=win_px_h,
                       calib_scale=frame.px_per_pt, region=region)


def crop(frame: Frame, region: Region) -> np.ndarray:
    x, y, w, h = region.to_pixels(frame.width, frame.height)
    return frame.image[y:y + h, x:x + w].copy()


def save_template(library: TemplateLibrary, name: str, frames: list[Frame], region: Region) -> TemplateRef:
    """Save a template for *region*; with several frames the per-pixel median is used."""
    if not region.is_valid():
        raise CalibrationError("The selected area is too small.")
    crops = [crop(f, region) for f in frames]
    if len({c.shape for c in crops}) != 1:
        crops = [crops[-1]]   # window resized between frames: use the latest only
    img = crops[0] if len(crops) == 1 else np.median(np.stack(crops), axis=0).astype(np.uint8)
    if img.shape[0] < 6 or img.shape[1] < 6:
        raise CalibrationError("The selected area is too small at this window size.")
    file = library.save(name, img)
    return region_template_ref(frames[-1], region, file)


def sample_color(frame: Frame, px: int, py: int, radius: int = 2) -> list[int]:
    h, w = frame.image.shape[:2]
    x0, x1 = max(0, px - radius), min(w, px + radius + 1)
    y0, y1 = max(0, py - radius), min(h, py + radius + 1)
    if x1 <= x0 or y1 <= y0:
        raise PlatformError("point outside frame")
    patch = frame.image[y0:y1, x0:x1].reshape(-1, 3)
    return [int(v) for v in np.median(patch, axis=0)]


# --------------------------------------------------------------------------- #
# Range bar
# --------------------------------------------------------------------------- #
@dataclass
class RangeCalibration:
    region: Region
    reading: Optional[RangeReading]
    method: str                         # "auto" | "manual"
    window_size: tuple[int, int] = (0, 0)
    fill_color: Optional[list] = None
    notes: list = field(default_factory=list)
    bar_extent: Optional[list] = None   # [0, 1] when the region was drawn tightly around the bar


def read_region(platform: Platform, frame: Frame, region: Region, profile: Profile) -> Optional[RangeReading]:
    """Read Range from *region* of a full-resolution *frame* (no input sent)."""
    img = crop(frame, region)
    if img.size == 0:
        return None
    rc = profile.range
    if platform.supports_ocr and rc.reader in ("auto", "ocr"):
        # The fake OCR in the simulator needs to know which area the image shows.
        win = frame.window
        sub = platform.capture(win, (region.x * win.w, region.y * win.h, region.w * win.w, region.h * win.h))
        for variant in prepare_for_ocr(sub.image):
            r = read_from_ocr(platform.ocr(variant))
            if r is not None:
                return r
    if rc.fill_color and rc.bar_extent and rc.reader in ("auto", "bar"):
        f = bar_fill_fraction(crop_extent(img, rc.bar_extent), rc.fill_color, rc.fill_tolerance)
        if f is not None:
            return RangeReading(f, 1.0, "", f"{f:.1%} of bar", 1.0 / max(img.shape[1], 1), "bar")
    return None


def auto_calibrate_range(platform: Platform, profile: Profile) -> RangeCalibration:
    if not platform.supports_ocr:
        raise CalibrationError("Automatic calibration needs Windows text recognition (OCR), which is not "
                               "available on this PC. Use 'Select the bar manually' instead.")
    frame = capture_full(platform, profile)
    win = frame.window
    top_h = AUTO_SEARCH_TOP * win.h
    top = platform.capture(win, (0.0, 0.0, win.w, top_h))
    # Small text reads better enlarged; OCR boxes are then divided back.
    k = 2.0 if top.width < 2200 else 1.0
    import cv2
    big = cv2.resize(top.image, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC) if k > 1 else top.image
    found = locate_range_text(platform.ocr(big), big.shape[1], big.shape[0])
    if found is None:
        raise CalibrationError("Could not find the Range bar's numbers near the top of the Roblox window. Sit at "
                               "the practice table so the bar is visible, or select it manually.")
    (bx, by, bw, bh), reading = found
    box = (int(bx / k), int(by / k), int(bw / k), int(bh / k))
    x, y, w, h = bar_region_around_text(box, top.width, top.height)
    region = Region.from_pixels(x, y, w, h, frame.width, frame.height)
    cal = RangeCalibration(region, None, "auto", (int(win.w), int(win.h)))
    cal.reading = read_region(platform, frame, region, profile) or reading
    return cal


def manual_range_region(platform: Platform, profile: Profile, frame: Frame, region: Region) -> RangeCalibration:
    if not region.is_valid():
        raise CalibrationError("The selected area is too small.")
    win = frame.window
    # A manual selection is drawn tightly around the bar, so the bar spans it.
    trial = copy.deepcopy(profile)
    trial.range.bar_extent = [0.0, 1.0]
    cal = RangeCalibration(region, read_region(platform, frame, region, trial), "manual", (int(win.w), int(win.h)),
                           bar_extent=[0.0, 1.0])
    if cal.reading is None:
        cal.notes.append("The Range could not be read from that area yet. If OCR is unavailable, sample the bar's "
                         "fill colour so the bar-fill reader can be used.")
    return cal


def apply_range_calibration(profile: Profile, cal: RangeCalibration) -> None:
    rc = profile.range
    rc.region = cal.region
    rc.calib_width, rc.calib_height = cal.window_size
    rc.bar_extent = list(cal.bar_extent) if cal.bar_extent else None
    if cal.fill_color is not None:
        rc.fill_color = cal.fill_color


# --------------------------------------------------------------------------- #
# Detection report ("Test detection": nothing is clicked)
# --------------------------------------------------------------------------- #
@dataclass
class DetectionReport:
    frame: Frame
    window_desc: str
    blank: bool
    ocr_available: bool
    range_reading: Optional[RangeReading] = None
    range_region: Optional[Region] = None
    disconnected: Optional[bool] = None
    watchers: list = None                                      # list[(name, Region, score)]
    ocr_texts: list = None

    def lines(self) -> list[str]:
        out = [self.window_desc]
        out.append("Screen looks blank / loading" if self.blank else "Screen content OK")
        out.append("Text recognition (OCR): available" if self.ocr_available
                   else "Text recognition (OCR): not available, so the bar-fill reader and images are used")
        if self.range_region is None:
            out.append("Range bar: not calibrated")
        elif self.range_reading is None:
            out.append("Range bar: calibrated, but could not be read right now")
        else:
            r = self.range_reading
            out.append(f"Range bar: read '{r.text}' via {'OCR' if r.source == 'ocr' else 'bar fill'}")
        if self.disconnected is not None:
            out.append("Disconnect message: shown" if self.disconnected else "Disconnect message: none")
        for name, _, score in self.watchers or []:
            out.append(f"Watcher '{name}': found (confidence {score:.2f})")
        if self.ocr_texts is not None:
            out.append("Text on screen: " + (", ".join(self.ocr_texts[:12]) or "(none)"))
        return out


def detection_report(platform: Platform, profile: Profile, library: TemplateLibrary) -> DetectionReport:
    """Run every recogniser once on the current screen."""
    from .vision.screen import is_blank_frame
    from .vision.templates import TemplateMatcher, to_gray

    full = capture_full(platform, profile)
    frame = downscale_frame(full, profile.general.classify_max_width)
    win = frame.window
    gray = to_gray(frame.image)
    matcher = TemplateMatcher()
    rep = DetectionReport(frame=frame, blank=is_blank_frame(frame.image), ocr_available=platform.supports_ocr,
                          watchers=[], window_desc=(f"Roblox window {win.w:.0f}×{win.h:.0f}"
                                                    f"{' (full screen)' if win.fullscreen else ''}"))
    rc = profile.range
    if rc.region is not None and rc.region.is_valid():
        rep.range_region = rc.region
        rep.range_reading = read_region(platform, full, rc.region, profile)
    for rule in profile.watchers.rules:
        t = library.load(rule.template)
        if t is None:
            continue
        search = (None if rule.search_whole_window or rule.template.region is None
                  else rule.template.region.expanded(0.5))
        m = matcher.find(frame, t, rule.template, search, rule.threshold, gray=gray)
        if m:
            rep.watchers.append((rule.name, Region.from_pixels(m.x, m.y, m.w, m.h, frame.width, frame.height),
                                 m.score))
    if platform.supports_ocr:
        try:
            full = platform.capture(win)          # the last capture was the bar; OCR the whole window
            texts = [r.text for r in platform.ocr(full.image)]
            rep.ocr_texts = texts
            joined = " ".join(texts).lower()
            rep.disconnected = any(k.lower() in joined for k in profile.disconnect.keywords)
        except Exception:  # noqa: BLE001
            rep.ocr_texts = None
    return rep
