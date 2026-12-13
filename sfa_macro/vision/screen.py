"""Whole-screen heuristics and helpers."""
from __future__ import annotations

import cv2
import numpy as np

from ..platform.base import Frame


def downscale_frame(frame: Frame, max_width: int) -> Frame:
    """Shrink a frame for classification; keeps coordinate conversion exact."""
    if frame.width <= max_width:
        return frame
    k = frame.width / float(max_width)
    new_h = max(1, int(round(frame.height / k)))
    img = cv2.resize(frame.image, (max_width, new_h), interpolation=cv2.INTER_AREA)
    return Frame(img, frame.window, frame.scale, frame.offset_pt, frame.timestamp, frame.downscale * k)


def dominant_fraction(img: np.ndarray) -> float:
    """Fraction of pixels in the most common brightness band (16 levels wide).

    Loading/blank screens are close to one flat colour (≥ ~0.8); 3D gameplay
    scenes spread across many bands.
    """
    small = cv2.resize(img, (96, 72), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY) if small.ndim == 3 else small
    hist = np.bincount((gray // 16).ravel(), minlength=16)
    return float(hist.max()) / gray.size


def is_blank_frame(img: np.ndarray, threshold: float = 0.8) -> bool:
    return dominant_fraction(img) >= threshold


def frames_differ(a: np.ndarray, b: np.ndarray, pixel_thresh: int = 30, frac: float = 0.002) -> bool:
    if a.shape != b.shape:
        return True
    d = cv2.absdiff(a, b)
    if d.ndim == 3:
        d = d.max(axis=2)
    return float((d > pixel_thresh).mean()) > frac
