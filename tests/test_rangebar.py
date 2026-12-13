"""Reading the Range bar: text parsing, OCR line grouping and the bar-fill fallback."""
import cv2
import numpy as np
import pytest

from sfa_macro.platform.base import OcrResult
from sfa_macro.vision.rangebar import (bar_fill_fraction, bar_region_around_text, crop_extent, format_range,
                                       learn_bar_extent, locate_range_text,
                                       parse_number, parse_range_text, prepare_for_ocr, read_from_ocr)


@pytest.mark.parametrize("text,cur,gate,area", [
    ("351/750", 351, 750, ""),
    ("SAVANNA 351 / 750", 351, 750, "SAVANNA"),
    ("DINO 2.51M / 10M", 2_510_000, 10_000_000, "DINO"),
    ("JUNGLE 1,234 / 3K", 1234, 3000, "JUNGLE"),
    ("2,51M / 10M", 2_510_000, 10_000_000, ""),         # decimal comma
    ("Range: 12.5K | 15K", 12_500, 15_000, ""),
    ("35l/75O", 351, 750, ""),                           # OCR confusions l→1, O→0
    ("1.2B / 5B", 1.2e9, 5e9, ""),
    ("7.07Qa/10Qa", 7.07e15, 1e16, ""),
])
def test_parse_range_text(text, cur, gate, area):
    r = parse_range_text(text)
    assert r is not None, text
    assert r.current == pytest.approx(cur) and r.gate == pytest.approx(gate)
    assert r.area == area


@pytest.mark.parametrize("text", ["", "hello", "Too Far!", "750", "5 / 0", "999999 / 3", "1.2.3/5", "12/xyz"])
def test_parse_range_text_rejects_non_readings(text):
    assert parse_range_text(text) is None


def test_display_step():
    assert parse_number("2.51", "M") == (pytest.approx(2_510_000), pytest.approx(10_000))
    assert parse_number("351", None) == (351, 1)
    with pytest.raises(ValueError):
        parse_number("1", "ZZ")


def test_format_range():
    assert format_range(351) == "351"
    assert format_range(2_510_000) == "2.51M"
    assert format_range(None) == "—"


def test_ocr_words_are_grouped_into_lines():
    words = [OcrResult("750", (120, 10, 30, 14)), OcrResult("SAVANNA", (0, 11, 60, 14)),
             OcrResult("351", (65, 9, 30, 14)), OcrResult("/", (100, 10, 8, 14)),
             OcrResult("Equip", (0, 80, 40, 14)), OcrResult("Best", (45, 80, 30, 14))]
    r = read_from_ocr(words)
    assert (r.current, r.gate, r.area) == (351, 750, "SAVANNA")
    box, reading = locate_range_text(words, 400, 200)
    assert box[1] <= 11 and box[0] == 0 and reading.current == 351
    x, y, w, h = bar_region_around_text(box, 400, 200)
    assert x == 0 and y >= 0 and x + w <= 400 and y + h <= 200 and w > box[2]


def _bar(frac, w=300, h=24, fill=(70, 205, 95), track=(40, 40, 40), text=True):
    img = np.full((h, w, 3), track, np.uint8)
    img[:, : int(round(w * frac))] = fill
    if text:      # white text with a dark outline across the middle, like the game
        cv2.putText(img, "351 / 750", (w // 3, h - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 4)
        cv2.putText(img, "351 / 750", (w // 3, h - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
    return img


def test_bar_fill_without_any_fill_is_unreadable():
    assert bar_fill_fraction(_bar(0.0), (70, 205, 95), 45) is None      # covered, hidden or not there


@pytest.mark.parametrize("frac", [0.02, 0.05, 0.25, 0.47, 0.5, 0.8, 1.0])
def test_bar_fill_fraction(frac):
    got = bar_fill_fraction(_bar(frac), (70, 205, 95), 45)
    assert got == pytest.approx(frac, abs=0.02)


def test_bar_fill_ignores_matching_colour_that_does_not_start_at_the_left():
    img = _bar(0.0, text=False)
    img[:, 200:240] = (70, 205, 95)
    assert bar_fill_fraction(img, (70, 205, 95), 45) is None


def test_bar_fill_tolerates_lighting_and_compression_noise():
    rng = np.random.default_rng(1)
    img = _bar(0.6).astype(np.int16) + rng.integers(-18, 18, size=(24, 300, 3))
    img = cv2.imdecode(cv2.imencode(".jpg", np.clip(img, 0, 255).astype(np.uint8))[1], cv2.IMREAD_COLOR)
    assert bar_fill_fraction(img, (70, 205, 95), 45) == pytest.approx(0.6, abs=0.03)


def test_prepare_for_ocr_enlarges_and_binarises():
    imgs = prepare_for_ocr(_bar(0.5))
    big, bw = imgs[-2], imgs[-1]                                   # after the optional solid-text image
    assert big.shape[0] >= 70 and bw.ndim == 3
    assert set(np.unique(bw)) <= {0, 255} and bw.mean() > 127     # dark text on light


def test_learn_bar_extent_inside_a_looser_crop():
    bar = _bar(0.4, w=300)
    crop = np.full((40, 420, 3), (200, 160, 110), np.uint8)       # sky around the bar
    crop[8:32, 60:360] = bar
    ext = learn_bar_extent(crop, (70, 205, 95), 45, 0.4)
    assert ext == (pytest.approx(60 / 420, abs=0.01), pytest.approx(360 / 420, abs=0.02))
    assert bar_fill_fraction(crop_extent(crop, ext), (70, 205, 95), 45) == pytest.approx(0.4, abs=0.02)
    assert learn_bar_extent(crop, (70, 205, 95), 45, 0.02) is None           # too little fill to tell
    assert learn_bar_extent(crop, (70, 205, 95), 45, 0.1) is None            # would extend past the crop
