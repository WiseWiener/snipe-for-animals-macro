"""Pure helpers from the platform layer (testable on any OS)."""
import importlib.util
import sys
import threading
import time
import types
from pathlib import Path

import numpy as np
import pytest

from sfa_macro.clock import RealClock, VirtualClock
from sfa_macro.platform.base import Frame, WindowInfo, parse_hotkey


def _load_macos_module_with_stub():
    """Import platform/macos.py with a stub Quartz so its pure helpers can be tested."""
    stub = types.ModuleType("Quartz")
    for name in ("CGWindowListCopyWindowInfo", "kCGNullWindowID", "kCGWindowListExcludeDesktopElements",
                 "kCGWindowListOptionOnScreenOnly"):
        setattr(stub, name, 0)
    sys.modules.setdefault("Quartz", stub)
    path = Path(__file__).resolve().parents[1] / "sfa_macro" / "platform" / "macos.py"
    spec = importlib.util.spec_from_file_location("sfa_macro.platform._macos_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def macos():
    mod = _load_macos_module_with_stub()
    yield mod
    if isinstance(sys.modules.get("Quartz"), types.ModuleType) and not hasattr(sys.modules["Quartz"], "CGEventPost"):
        del sys.modules["Quartz"]


@pytest.mark.parametrize("info,layout", [
    ((2 << 12) | 2, "BGRA"),     # little-endian, premultiplied first (typical macOS capture)
    ((2 << 12) | 1, "ABGR"),     # little-endian, premultiplied last
    (2, "ARGB"),                 # big-endian, alpha first
    (1, "RGBA"),                 # big-endian, alpha last
])
def test_packed_rows_to_bgr_all_layouts_with_row_padding(macos, info, layout):
    h, w, pad = 3, 5, 12
    rng = np.random.default_rng(0)
    bgr = rng.integers(0, 256, size=(h, w, 3), dtype=np.uint8)
    chan = {"B": bgr[..., 0], "G": bgr[..., 1], "R": bgr[..., 2], "A": np.full((h, w), 255, np.uint8)}
    px = np.stack([chan[c] for c in layout], axis=2)
    rows = np.zeros((h, w * 4 + pad), np.uint8)
    rows[:, : w * 4] = px.reshape(h, w * 4)
    out = macos.packed_rows_to_bgr(rows.tobytes(), w, h, w * 4 + pad, info)
    assert out.shape == (h, w, 3)
    assert np.array_equal(out, bgr)


def test_short_buffer_rejected(macos):
    with pytest.raises(macos.PlatformError):
        macos.packed_rows_to_bgr(b"\0" * 10, 5, 5, 20, 0)


def test_parse_hotkey():
    mods, key = parse_hotkey("Ctrl+Option+X")
    assert mods == {"ctrl", "option"} and key == "x"
    assert parse_hotkey("f8") == (frozenset(), "f8")
    for bad in ("", "x", "ctrl+", "hyper+x", "ctrl+banana"):
        with pytest.raises(ValueError):
            parse_hotkey(bad)


def test_frame_retina_coordinate_conversion():
    win = WindowInfo(1, 1, "Roblox", "", x=100, y=50, w=800, h=600)
    img = np.zeros((1200, 1600, 3), np.uint8)            # Retina: 2 px per point
    f = Frame(img, win, scale=2.0)
    assert f.to_screen_point(800, 600) == (500.0, 350.0)
    assert f.window_frac_of(800, 600) == (0.5, 0.5)
    sub = Frame(np.zeros((100, 100, 3), np.uint8), win, 2.0, offset_pt=(400, 300))
    assert sub.to_screen_point(0, 0) == (500.0, 350.0)
    small = Frame(np.zeros((600, 800, 3), np.uint8), win, 2.0, downscale=2.0)
    assert small.to_screen_point(400, 300) == (500.0, 350.0)


def test_window_contains_margin():
    win = WindowInfo(1, 1, "Roblox", "", x=0, y=0, w=100, h=100)
    assert win.contains(50, 50, 3)
    assert not win.contains(1, 50, 3)
    assert not win.contains(150, 50)


def test_virtual_clock():
    c = VirtualClock(start=0)
    c.wait(1.5)
    assert c.now() == 1.5
    c.sleep_until(1.0)
    assert c.now() == 1.5
    c.sleep_until(3.0)
    assert c.now() == 3.0
    ev = threading.Event()
    ev.set()
    assert c.wait(5, ev) is True and c.now() == 3.0


def test_real_clock_sleep_until_precision():
    c = RealClock()
    errs = []
    for _ in range(20):
        target = c.now() + 0.01
        c.sleep_until(target)
        errs.append(c.now() - target)
    assert max(errs) < 0.003, errs


def test_real_clock_sleep_until_interrupted():
    c = RealClock()
    ev = threading.Event()
    threading.Timer(0.05, ev.set).start()
    t0 = time.perf_counter()
    assert c.sleep_until(c.now() + 2.0, ev) is True
    assert time.perf_counter() - t0 < 0.5
