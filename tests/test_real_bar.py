"""The real game's Range bar, from a user's diagnostics (1.0.1, 2560×1417 window).

The picture shows "725M / 750M": white letters with a thick black outline on a
red bar. Windows OCR had read it as "25M / 750M" from the enlarged colour
image, and nothing from the thresholded one."""
import sys
import warnings
from pathlib import Path

import cv2
import numpy as np
import pytest

from sfa_macro.vision.rangebar import parse_range_text, prepare_for_ocr, read_from_ocr, solid_text_image

REAL_BAR = Path(__file__).parent / "data" / "real_bar_725M_of_750M.png"


@pytest.fixture(scope="module")
def bar():
    img = cv2.imread(str(REAL_BAR))
    assert img is not None and img.shape == (67, 489, 3)
    return img


def test_solid_text_image_keeps_each_letter_whole(bar):
    solid = solid_text_image(bar)
    assert solid is not None
    assert prepare_for_ocr(bar)[0] is not None and prepare_for_ocr(bar)[0].shape == solid.shape
    ink = (solid[:, :, 0] < 128).astype(np.uint8)
    n, _lab, stats, _c = cv2.connectedComponentsWithStats(ink, connectivity=8)
    glyphs = [s for s in stats[1:] if s[cv2.CC_STAT_AREA] > 30]
    # 7 2 5 M / 7 5 0 M: nine solid glyphs on one line, no outline fragments
    assert len(glyphs) == 9, [tuple(s) for s in glyphs]
    tops = [s[cv2.CC_STAT_TOP] for s in glyphs]
    heights = [s[cv2.CC_STAT_HEIGHT] for s in glyphs]
    assert max(tops) - min(tops) < 0.25 * max(heights)
    assert min(heights) > 30                         # big enough for OCR


def test_solid_text_image_skips_images_without_white_lettering():
    assert solid_text_image(np.full((60, 400, 3), (40, 60, 200), np.uint8)) is None     # bar, no text
    assert solid_text_image(np.full((60, 400, 3), 255, np.uint8)) is None               # all white


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows OCR")
def test_windows_ocr_reads_the_real_bar(bar):
    from sfa_macro.platform.windows import WinPlatform
    plat = WinPlatform()
    try:
        if not plat.supports_ocr:
            pytest.skip("Windows OCR not available")
        texts = []
        for img in prepare_for_ocr(bar):
            r = read_from_ocr(plat.ocr(img))
            texts.append(r.text if r else None)
        warnings.warn(f"Windows OCR on the real bar, per image version: {texts}", stacklevel=1)
        first = parse_range_text(texts[0] or "")
        assert first is not None and (first.current, first.gate) == (725e6, 750e6), texts
    finally:
        plat.close()
