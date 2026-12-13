"""Reading the Range progress bar.

Guides describe a bar across the top of the screen that shows your Range
against the next area's gate, as text such as ``351/750`` or
``DINO 2.51M / 10M`` (RESEARCH.md §4). Two readers are provided:

* **Text** (preferred): Windows' built-in OCR reads the bar's text, which is
  parsed into ``current``, ``gate`` and the area label. Numbers use the
  abbreviations Roblox simulators use (K, M, B, T, Qa, ...).
* **Bar fill** (fallback): the length of the coloured fill from the bar's left
  end, as a fraction of the bar. It needs a sampled fill colour and gives a
  percentage only.

Both are pure functions of an image, so they are tested without a game.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Optional, Sequence

import cv2
import numpy as np

from ..platform.base import OcrResult

SUFFIXES: dict[str, float] = {
    "": 1.0, "K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12, "QA": 1e15, "QI": 1e18,
    "SX": 1e21, "SP": 1e24, "OC": 1e27, "NO": 1e30, "DC": 1e33,
}
_SUFFIX_RE = "QA|QI|SX|SP|OC|NO|DC|K|M|B|T"
_NUM = rf"(\d+(?:[.,]\d+)*)\s*({_SUFFIX_RE})?"
# "/" is often read as "|", "\", "l" or "I"; accept those only between two numbers.
_PAIR_RE = re.compile(rf"{_NUM}\s*(?:/|\||\\|l|I|1(?=\s))\s*{_NUM}", re.IGNORECASE)
_AREA_RE = re.compile(r"([A-Za-z][A-Za-z ]{1,24}?)\s*$")


@dataclass(frozen=True)
class RangeReading:
    current: float
    gate: float
    area: str = ""
    text: str = ""
    step: float = 1.0            # smallest change the display can show (e.g. 0.01M → 10 000)
    source: str = "ocr"          # "ocr" or "bar"

    @property
    def fraction(self) -> float:
        return 0.0 if self.gate <= 0 else min(1.0, max(0.0, self.current / self.gate))


def _fix_digits(text: str) -> str:
    """Undo common OCR confusions *inside* numbers (O→0, l/I→1, S→5 before a digit)."""
    out = []
    for i, ch in enumerate(text):
        prev = text[i - 1] if i else ""
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if ch in "Oo" and (prev.isdigit() or prev in ".,") and (nxt.isdigit() or nxt in ".,/ " or not nxt):
            ch = "0"
        elif ch in "Oo" and nxt.isdigit():
            ch = "0"
        elif ch in "lI|" and prev.isdigit() and nxt.isdigit():
            ch = "1"
        out.append(ch)
    return "".join(out)


def parse_number(digits: str, suffix: Optional[str]) -> tuple[float, float]:
    """``("2.51", "M")`` → ``(2_510_000.0, 10_000.0)``: value and display step."""
    mult = SUFFIXES.get((suffix or "").upper())
    if mult is None:
        raise ValueError(f"unknown suffix {suffix!r}")
    s = digits
    # Thousands separators: "1,234" / "12,345,678". A comma followed by something
    # other than exactly three digits is a decimal comma ("2,51M").
    if "," in s and "." not in s and not re.fullmatch(r"\d{1,3}(,\d{3})+", s):
        s = s.replace(",", ".")
    s = s.replace(",", "")
    if s.count(".") > 1:
        raise ValueError(f"cannot read {digits!r}")
    value = float(s) * mult
    decimals = len(s.split(".")[1]) if "." in s else 0
    return value, (10.0 ** -decimals) * mult


def parse_range_text(text: str) -> Optional[RangeReading]:
    """Find ``current / gate`` in OCR text. Returns ``None`` when absent or implausible."""
    if not text:
        return None
    t = _fix_digits(" ".join(text.split()))
    best: Optional[RangeReading] = None
    for m in _PAIR_RE.finditer(t):
        try:
            cur, step = parse_number(m.group(1), m.group(2))
            gate, _ = parse_number(m.group(3), m.group(4))
        except ValueError:
            continue
        if not (math.isfinite(cur) and math.isfinite(gate)) or gate <= 0 or cur < 0:
            continue
        if cur > gate * 100:          # far beyond the gate: almost certainly a misread
            continue
        area_m = _AREA_RE.search(t[:m.start()])
        area = area_m.group(1).strip().upper() if area_m else ""
        reading = RangeReading(cur, gate, area, m.group(0), step)
        if best is None or len(m.group(0)) > len(best.text):
            best = reading
    return best


def ocr_lines(results: Sequence[OcrResult]) -> list[tuple[str, tuple[int, int, int, int]]]:
    """Group OCR words into lines (by vertical overlap), left to right."""
    items = sorted(results, key=lambda r: (r.box[1], r.box[0]))
    lines: list[list[OcrResult]] = []
    for r in items:
        cy = r.box[1] + r.box[3] / 2
        for line in lines:
            ly0 = min(x.box[1] for x in line)
            ly1 = max(x.box[1] + x.box[3] for x in line)
            if ly0 <= cy <= ly1:
                line.append(r)
                break
        else:
            lines.append([r])
    out = []
    for line in lines:
        line.sort(key=lambda r: r.box[0])
        x0 = min(r.box[0] for r in line)
        y0 = min(r.box[1] for r in line)
        x1 = max(r.box[0] + r.box[2] for r in line)
        y1 = max(r.box[1] + r.box[3] for r in line)
        out.append((" ".join(r.text for r in line), (x0, y0, x1 - x0, y1 - y0)))
    return out


def read_from_ocr(results: Sequence[OcrResult]) -> Optional[RangeReading]:
    """Best Range reading among OCR lines (whole text as a last resort)."""
    lines = ocr_lines(results)
    for text, _box in lines:
        r = parse_range_text(text)
        if r is not None:
            return r
    return parse_range_text(" ".join(t for t, _ in lines))


def prepare_for_ocr(img: np.ndarray, target_text_px: int = 40) -> list[np.ndarray]:
    """Images to try, in order: the crop enlarged so text is about
    *target_text_px* tall, then a high-contrast version (Roblox draws white
    text with a dark outline, which OCR engines read better as dark on light)."""
    h = img.shape[0]
    scale = float(np.clip(target_text_px * 2.0 / max(h, 1), 1.0, 6.0))
    big = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC) if scale > 1.01 else img
    gray = cv2.cvtColor(big, cv2.COLOR_BGR2GRAY) if big.ndim == 3 else big
    _thr, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if np.mean(bw) < 127:          # mostly dark → text is light: invert to dark-on-light
        bw = 255 - bw
    pad = cv2.copyMakeBorder(cv2.cvtColor(bw, cv2.COLOR_GRAY2BGR), 12, 12, 12, 12,
                             cv2.BORDER_CONSTANT, value=(255, 255, 255))
    return [big, pad]


# --------------------------------------------------------------------------- #
# Bar-fill reader
# --------------------------------------------------------------------------- #
def bar_fill_fraction(img: np.ndarray, fill_bgr: Sequence[int], tolerance: float,
                      max_gap_frac: float = 0.06) -> Optional[float]:
    """Fraction of the bar (the whole crop) covered by the fill, from the left.

    A column counts as filled when at least a quarter of its pixels are within
    *tolerance* of the fill colour (the bar's text covers the middle rows).
    Gaps up to *max_gap_frac* of the width (letters drawn over the fill) are
    bridged. Returns ``None`` when the left end is not filled at all and the
    crop does not look like a bar (nothing matching anywhere).
    """
    if img is None or img.size == 0:
        return None
    diff = img.astype(np.int16) - np.asarray(fill_bgr, np.int16).reshape(1, 1, 3)
    dist = np.sqrt((diff.astype(np.float32) ** 2).sum(axis=2))
    match = (dist <= tolerance).mean(axis=0) >= 0.25
    w = match.shape[0]
    if not match.any():
        return 0.0
    max_gap = max(1, int(round(w * max_gap_frac)))
    idx = np.flatnonzero(match)
    if idx[0] > max_gap:          # the fill always starts at the left end
        return 0.0
    end = idx[0]
    for i in idx[1:]:
        if i - end - 1 > max_gap:
            break
        end = i
    return float(min(1.0, (end + 1) / w))


def locate_range_text(results: Sequence[OcrResult], img_w: int, img_h: int
                      ) -> Optional[tuple[tuple[int, int, int, int], RangeReading]]:
    """For automatic calibration: the box (pixels) of a line that parses as a
    Range reading, preferring lines near the top of the image."""
    found = []
    for text, box in ocr_lines(results):
        r = parse_range_text(text)
        if r is not None:
            found.append((box[1], box, r))
    if not found:
        return None
    found.sort(key=lambda f: f[0])
    _y, box, reading = found[0]
    return box, reading


def bar_region_around_text(box: tuple[int, int, int, int], img_w: int, img_h: int
                           ) -> tuple[int, int, int, int]:
    """Expand a text box to cover the bar drawn behind it (pixels, clamped)."""
    x, y, w, h = box
    pad_x = max(int(w * 0.6), int(img_w * 0.04))
    pad_y = max(int(h * 0.6), 4)
    x0, y0 = max(0, x - pad_x), max(0, y - pad_y)
    x1, y1 = min(img_w, x + w + pad_x), min(img_h, y + h + pad_y)
    return x0, y0, x1 - x0, y1 - y0


def format_range(v: Optional[float]) -> str:
    """Display a Range value the way the game abbreviates it (``2.51M``)."""
    if v is None or not math.isfinite(v):
        return "—"
    if abs(v) < 1000:
        return f"{v:,.0f}"
    for suffix, mult in sorted(SUFFIXES.items(), key=lambda kv: -kv[1]):
        if mult > 1 and abs(v) >= mult:
            q = v / mult
            text = f"{q:.2f}".rstrip("0").rstrip(".") if q < 100 else f"{q:.0f}"
            return f"{text}{suffix.title() if len(suffix) > 1 else suffix}"
    return f"{v:,.0f}"
