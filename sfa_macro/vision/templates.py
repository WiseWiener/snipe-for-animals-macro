"""Scale-aware template matching.

Templates are captured from the user's own screen during calibration and
stored with the window size and display scale at capture time. When the window
is later resized, moved to another display or switched to full screen, the
matcher derives candidate scales from that metadata (Roblox UI may scale with
window width, window height, or stay fixed in points) and refines around them.
"""
from __future__ import annotations

import hashlib
import logging
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from ..config import Region, TemplateRef, is_bare_filename
from ..platform.base import Frame

log = logging.getLogger(__name__)


@dataclass
class Match:
    x: int
    y: int
    w: int
    h: int
    score: float
    scale: float

    @property
    def center(self) -> tuple[float, float]:
        return self.x + self.w / 2.0, self.y + self.h / 2.0


def to_gray(img: np.ndarray) -> np.ndarray:
    return img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


class TemplateLibrary:
    """Loads and caches template images from a profile's templates folder."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self._cache: dict[str, tuple[float, np.ndarray]] = {}

    def path_for(self, file: str) -> Optional[Path]:
        """Path of a template file, or ``None`` if *file* would leave the folder.

        Profiles can be imported from other people, so a stored file name is
        never trusted to stay inside ``templates/``.
        """
        if not is_bare_filename(file):
            return None
        root = self.folder.resolve()
        path = (self.folder / file).resolve()
        if path.parent != root:
            return None
        return path

    def delete(self, file: str) -> bool:
        path = self.path_for(file)
        if path is None:
            log.warning("refusing to delete template outside the profile: %r", file)
            return False
        self._cache.pop(file, None)
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False

    def load(self, ref: TemplateRef) -> Optional[np.ndarray]:
        if ref is None or not ref.is_set():
            return None
        path = self.path_for(ref.file)
        if path is None:
            log.warning("ignoring template with an unsafe file name: %r", ref.file)
            return None
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return None
        cached = self._cache.get(ref.file)
        if cached and cached[0] == mtime:
            return cached[1]
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is None:
            log.warning("template %s could not be read", path)
            return None
        self._cache[ref.file] = (mtime, img)
        return img

    def save(self, name: str, image: np.ndarray) -> str:
        self.folder.mkdir(parents=True, exist_ok=True)
        fname = f"{name}.png"
        if self.path_for(fname) is None:
            raise ValueError(f"invalid template name {name!r}")
        if not cv2.imwrite(str(self.folder / fname), image):
            raise OSError(f"could not write template {fname}")
        self._cache.pop(fname, None)
        return fname


class TemplateMatcher:
    REFINE = (1.0, 0.94, 1.06, 0.88, 1.12)
    MIN_SIZE = 6
    FLAT_RMSE_ZERO = 32.0   # RMS grey-level difference that scores 0 for flat templates

    def __init__(self):
        self._best_scale: dict[str, float] = {}
        self._resized: dict[tuple[str, float], np.ndarray] = {}

    def candidate_scales(self, frame: Frame, ref: TemplateRef) -> list[float]:
        ppp = frame.px_per_pt
        win_w_px = frame.window.w * ppp
        win_h_px = frame.window.h * ppp
        cands = [win_w_px / ref.calib_width, win_h_px / ref.calib_height,
                 ppp / max(ref.calib_scale, 1e-6)]
        out: list[float] = []
        for c in cands:
            if c > 0 and all(abs(c - o) / o > 0.03 for o in out):
                out.append(c)
        return out

    def _resize(self, key: str, tpl: np.ndarray, s: float) -> Optional[np.ndarray]:
        s = round(s, 3)
        k = (key, s)
        r = self._resized.get(k)
        if r is None:
            h, w = tpl.shape[:2]
            nw, nh = int(round(w * s)), int(round(h * s))
            if nw < self.MIN_SIZE or nh < self.MIN_SIZE:
                return None
            interp = cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR
            r = to_gray(cv2.resize(tpl, (nw, nh), interpolation=interp))
            if len(self._resized) > 256:
                self._resized.clear()
            self._resized[k] = r
        return r

    def find(self, frame: Frame, template: np.ndarray, ref: TemplateRef,
             search: Optional[Region] = None, threshold: float = 0.8,
             gray: Optional[np.ndarray] = None) -> Optional[Match]:
        """Best match of *template* in *frame* (optionally inside *search*, given in
        window fractions). Returns ``None`` when the best score < *threshold*."""
        img = gray if gray is not None else to_gray(frame.image)
        H, W = img.shape[:2]
        ox = oy = 0
        if search is not None:
            # search region is in window fractions; translate into this frame's pixels
            ppp = frame.px_per_pt
            x0 = int((search.x * frame.window.w - frame.offset_pt[0]) * ppp)
            y0 = int((search.y * frame.window.h - frame.offset_pt[1]) * ppp)
            x1 = int(((search.x + search.w) * frame.window.w - frame.offset_pt[0]) * ppp)
            y1 = int(((search.y + search.h) * frame.window.h - frame.offset_pt[1]) * ppp)
            x0, y0 = max(0, x0), max(0, y0)
            x1, y1 = min(W, x1), min(H, y1)
            if x1 - x0 < self.MIN_SIZE or y1 - y0 < self.MIN_SIZE:
                return None
            img = img[y0:y1, x0:x1]
            ox, oy = x0, y0
        # Key the caches by content, not file name: re-calibrating overwrites
        # meter.png, and every profile uses the same file names.
        key = f"{ref.file}:{template.shape}:{hashlib.blake2b(template.tobytes(), digest_size=8).hexdigest()}"
        base = self.candidate_scales(frame, ref)
        tried: list[float] = []
        order: list[float] = []
        if key in self._best_scale:
            order.append(self._best_scale[key])
        for b in base:
            order.extend(b * r for r in self.REFINE)
        best: Optional[Match] = None
        for s in order:
            if any(abs(s - t) < 0.01 for t in tried):
                continue
            tried.append(s)
            t = self._resize(key, template, s)
            if t is None or t.shape[0] > img.shape[0] or t.shape[1] > img.shape[1]:
                continue
            if float(t.std()) < 2.0:
                # Flat template: normalised correlation is undefined. Use the
                # absolute RMS difference (normalised SQDIFF only compares
                # brightness and would "match" any textured scene).
                res = cv2.matchTemplate(img, t, cv2.TM_SQDIFF)
                min_v, _, min_loc, _ = cv2.minMaxLoc(res)
                rmse = math.sqrt(max(0.0, float(min_v)) / t.size)
                score, loc = max(0.0, 1.0 - rmse / self.FLAT_RMSE_ZERO), min_loc
            else:
                res = cv2.matchTemplate(img, t, cv2.TM_CCOEFF_NORMED)
                np.nan_to_num(res, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
                _, max_v, _, max_loc = cv2.minMaxLoc(res)
                score, loc = float(max_v), max_loc
            if best is None or score > best.score:
                best = Match(loc[0] + ox, loc[1] + oy, t.shape[1], t.shape[0], score, s)
            if score >= max(threshold, 0.9):
                break   # good enough; skip the remaining scales
        if best is not None and best.score >= threshold:
            self._best_scale[key] = best.scale
            return best
        return None
