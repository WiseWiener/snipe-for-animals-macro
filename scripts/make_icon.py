"""Draws the application icon (crosshair + paw print) and writes
packaging/icon.png, packaging/icon.ico (16–256 px, PNG-compressed) and
sfa_macro/gui/icon.png. Run: python scripts/make_icon.py"""
import struct
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]


def draw(size: int) -> np.ndarray:
    S = 1024
    img = np.zeros((S, S, 4), np.uint8)
    r = int(S * 0.2)
    bg = (46, 32, 24, 255)               # BGRA dark slate
    cv2.rectangle(img, (r, 0), (S - r, S), bg, -1)
    cv2.rectangle(img, (0, r), (S, S - r), bg, -1)
    for cx, cy in ((r, r), (S - r, r), (r, S - r), (S - r, S - r)):
        cv2.circle(img, (cx, cy), r, bg, -1)
    c = S // 2
    accent = (60, 170, 255, 255)         # orange
    cv2.circle(img, (c, c), int(S * 0.34), accent, int(S * 0.045), cv2.LINE_AA)
    for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0)):
        p0 = (c + dx * int(S * 0.24), c + dy * int(S * 0.24))
        p1 = (c + dx * int(S * 0.44), c + dy * int(S * 0.44))
        cv2.line(img, p0, p1, accent, int(S * 0.045), cv2.LINE_AA)
    paw = (235, 240, 245, 255)
    cv2.ellipse(img, (c, c + int(S * 0.06)), (int(S * 0.11), int(S * 0.09)), 0, 0, 360, paw, -1, cv2.LINE_AA)
    for ang, dist, rad in ((-58, 0.17, 0.045), (-20, 0.19, 0.05), (20, 0.19, 0.05), (58, 0.17, 0.045)):
        a = np.deg2rad(ang - 90)
        x = int(c + np.cos(a) * S * dist)
        y = int(c + int(S * 0.04) + np.sin(a) * S * dist)
        cv2.circle(img, (x, y), int(S * rad), paw, -1, cv2.LINE_AA)
    return cv2.resize(img, (size, size), interpolation=cv2.INTER_AREA)


def write_ico(path: Path, sizes=(16, 24, 32, 48, 64, 128, 256)) -> None:
    blobs = [cv2.imencode(".png", draw(s))[1].tobytes() for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = b""
    for s, blob in zip(sizes, blobs, strict=False):
        entries += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)
    path.write_bytes(header + entries + b"".join(blobs))


if __name__ == "__main__":
    (ROOT / "packaging").mkdir(exist_ok=True)
    png = draw(512)
    cv2.imwrite(str(ROOT / "packaging" / "icon.png"), png)
    cv2.imwrite(str(ROOT / "sfa_macro" / "gui" / "icon.png"), draw(256))
    write_ico(ROOT / "packaging" / "icon.ico")
    print("icons written")
