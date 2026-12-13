"""Windows backend logic, run on any OS against a fake Win32 layer.

What this covers: struct layouts (the classic SendInput bug is a wrong INPUT
size), key and hotkey tables, absolute-coordinate maths, window matching,
full-screen detection, capture-path selection (screen vs. PrintWindow), the
exact input records sent, elevation (UIPI) handling and hotkey dispatch.
What it cannot cover: that real Windows answers these calls as documented.
That needs the manual checklist in docs/TESTING.md.
"""
from __future__ import annotations

import ctypes

import numpy as np
import pytest

from sfa_macro.platform import windows as W
from sfa_macro.platform.base import MAC_KEYCODES, PermissionMissing, PlatformError, WindowInfo, parse_hotkey


# --------------------------------------------------------------------------- structs
@pytest.mark.parametrize("struct,size", [
    (W.RECT, 16), (W.POINT, 8), (W.MOUSEINPUT, 32), (W.KEYBDINPUT, 24), (W.HARDWAREINPUT, 8),
    (W.INPUT, 40), (W.BITMAPINFOHEADER, 40), (W.MONITORINFO, 40), (W.MSG, 48), (W.TOKEN_ELEVATION, 4)])
def test_struct_sizes_match_win64(struct, size):
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        pytest.skip("sizes are for 64-bit Windows")
    assert ctypes.sizeof(struct) == size


def test_input_union_offset_win64():
    # The union starts at offset 8 on x64 (DWORD type + 4 bytes padding).
    assert W.INPUT.u.offset == 8


# --------------------------------------------------------------------------- tables
def test_every_key_name_has_scan_and_vk_codes():
    assert set(MAC_KEYCODES) <= set(W.WIN_SCANCODES)
    assert set(MAC_KEYCODES) <= set(W.WIN_VK)


def test_scan_codes_known_values():
    assert W.WIN_SCANCODES["e"] == (0x12, False)
    assert W.WIN_SCANCODES["space"] == (0x39, False)
    assert W.WIN_SCANCODES["1"] == (0x02, False)
    assert W.WIN_SCANCODES["0"] == (0x0B, False)
    assert W.WIN_SCANCODES["m"] == (0x32, False)
    assert W.WIN_SCANCODES["f10"] == (0x44, False)
    assert W.WIN_SCANCODES["f12"] == (0x58, False)
    assert W.WIN_SCANCODES["left"] == (0x4B, True)


def test_hotkey_to_win():
    mods, vk = W.hotkey_to_win("ctrl+option+x")
    assert mods == W.MOD_CONTROL | W.MOD_ALT | W.MOD_NOREPEAT
    assert vk == ord("X")
    mods, vk = W.hotkey_to_win("cmd+shift+f8")
    assert mods == W.MOD_WIN | W.MOD_SHIFT | W.MOD_NOREPEAT
    assert vk == 0x77
    with pytest.raises(ValueError):
        W.hotkey_to_win("x")


def test_key_input_records():
    rec = W.key_input("e", up=False)
    assert rec.type == W.INPUT_KEYBOARD
    assert rec.u.ki.wScan == 0x12 and rec.u.ki.wVk == 0
    assert rec.u.ki.dwFlags == W.KEYEVENTF_SCANCODE
    rec = W.key_input("up", up=True)
    assert rec.u.ki.dwFlags == W.KEYEVENTF_SCANCODE | W.KEYEVENTF_EXTENDEDKEY | W.KEYEVENTF_KEYUP
    with pytest.raises(PlatformError):
        W.key_input("nope", up=False)


# --------------------------------------------------------------------------- maths
@pytest.mark.parametrize("vs", [(0, 0, 1920, 1080), (0, 0, 2560, 1440), (-1920, 0, 3840, 1080),
                                (0, -1080, 1920, 2160), (0, 0, 7680, 2160), (0, 0, 1366, 768)])
def test_absolute_coordinates_round_trip_exactly(vs):
    vx, vy, vw, vh = vs
    xs = list(range(vx, vx + vw, max(1, vw // 97))) + [vx, vx + vw - 1]
    ys = list(range(vy, vy + vh, max(1, vh // 89))) + [vy, vy + vh - 1]
    for x in xs:
        for y in ys[:5]:
            assert W.from_absolute(*W.to_absolute(x, y, vs), vs) == (x, y)
    for y in ys:
        assert W.from_absolute(*W.to_absolute(xs[3], y, vs), vs) == (xs[3], y)


def test_absolute_coordinates_clamp_to_desktop():
    vs = (0, 0, 1920, 1080)
    assert W.from_absolute(*W.to_absolute(-50, 5000, vs), vs) == (0, 1079)


def test_bgra_to_bgr():
    raw = np.zeros((3, 4, 4), np.uint8)
    raw[..., 0], raw[..., 1], raw[..., 2], raw[..., 3] = 10, 20, 30, 255
    out = W.bgra_to_bgr(raw.tobytes(), 4, 3)
    assert out.shape == (3, 4, 3) and out.flags["C_CONTIGUOUS"]
    assert tuple(out[2, 3]) == (10, 20, 30)
    with pytest.raises(PlatformError):
        W.bgra_to_bgr(b"\0" * 10, 4, 3)


def test_game_window_matching():
    names = ["Roblox", "RobloxPlayer"]
    assert W.is_game_window("RobloxPlayerBeta", "Roblox", names)
    assert W.is_game_window("RobloxPlayerBeta", "", names)             # title not needed
    assert W.is_game_window("Windows10Universal", "Roblox", names)     # Microsoft Store version
    assert W.is_game_window("", "Roblox", names)                       # process name hidden
    assert not W.is_game_window("chrome", "Roblox - Google Chrome", names)
    assert not W.is_game_window("RobloxStudioBeta", "Place1 - Roblox Studio", names)
    assert not W.is_game_window("explorer", "", names)
    assert W.is_game_window("MyLauncher", "Something", ["mylauncher"])   # user-configured process name


# --------------------------------------------------------------------------- fake Win32
class FakeWin:
    def __init__(self, hwnd, pid, exe, title, client, visible=True, minimized=False, cloaked=False,
                 ex_style=0, frame=None, alpha0=False, store_child=None):
        self.hwnd, self.pid, self.exe, self.title = hwnd, pid, exe, title
        self.client = client
        self.visible, self.minimized, self.cloaked, self.ex_style = visible, minimized, cloaked, ex_style
        self.frame = frame or (client[0] - 8, client[1] - 31, client[2] + 16, client[3] + 39)
        self.alpha0, self.store_child = alpha0, store_child


class FakeApi:
    def __init__(self, screen_w=1920, screen_h=1080):
        self.windows: list[FakeWin] = []          # front to back
        self.foreground = 0
        self.vs = (0, 0, screen_w, screen_h)
        self.monitors = [(0, 0, screen_w, screen_h)]
        self.screen = np.zeros((screen_h, screen_w, 3), np.uint8)
        self.window_images: dict[int, np.ndarray] = {}
        self.cursor = (100, 100)
        self.sent: list = []
        self.swapped = False
        self.elevated: dict[int, object] = {}
        self.self_is_elevated = False
        self.grab_calls = 0
        self.print_calls = 0
        self.send_result = None
        self.children: dict[int, tuple] = {}

    def add(self, w: FakeWin) -> FakeWin:
        self.windows.append(w)
        return w

    def _w(self, hwnd):
        return next((w for w in self.windows if w.hwnd == hwnd), None)

    def top_level_windows(self):
        return [w.hwnd for w in self.windows]

    def is_window(self, hwnd):
        return self._w(hwnd) is not None

    def is_visible(self, hwnd):
        return self._w(hwnd).visible

    def is_minimized(self, hwnd):
        return self._w(hwnd).minimized

    def is_cloaked(self, hwnd):
        return self._w(hwnd).cloaked

    def title(self, hwnd):
        return self._w(hwnd).title

    def pid(self, hwnd):
        w = self._w(hwnd)
        return w.pid if w else 0

    def process_name(self, pid):
        return next((w.exe for w in self.windows if w.pid == pid), "")

    def client_rect(self, hwnd):
        w = self._w(hwnd)
        if w is None:                          # a child window (Store CoreWindow)
            return self.children[hwnd]
        return w.client

    def visible_rect(self, hwnd):
        return self._w(hwnd).frame

    def window_rect(self, hwnd):
        x, y, w, h = self._w(hwnd).frame
        return x - 7, y, w + 14, h + 7           # plus invisible resize borders

    def fully_transparent(self, hwnd):
        return self._w(hwnd).alpha0

    def store_content_window(self, hwnd):
        return self._w(hwnd).store_child or 0

    def ex_style(self, hwnd):
        return self._w(hwnd).ex_style

    def monitor_rect(self, hwnd):
        cx, cy = self._w(hwnd).client[:2]
        for m in self.monitors:
            if m[0] <= cx < m[0] + m[2] and m[1] <= cy < m[1] + m[3]:
                return m
        return self.monitors[0]

    def foreground_window(self):
        return self.foreground

    def root_window_at(self, x, y):
        for w in self.windows:
            if not w.visible or w.minimized or w.ex_style & W.WS_EX_TRANSPARENT:
                continue
            fx, fy, fw, fh = w.frame
            if fx <= x < fx + fw and fy <= y < fy + fh:
                return w.hwnd
        return 0

    def virtual_screen(self):
        return self.vs

    def buttons_swapped(self):
        return self.swapped

    def grab_screen(self, x, y, w, h):
        self.grab_calls += 1
        return self.screen[y:y + h, x:x + w].copy()

    def print_window(self, hwnd, w, h):
        """Renders the window rect (w×h) with the client image at its offset."""
        self.print_calls += 1
        img = self.window_images.get(hwnd)
        if img is None:
            return None
        wx, wy, ww, wh = self.window_rect(hwnd)
        assert (ww, wh) == (w, h)
        cx, cy, cw, ch = self.client_rect(hwnd)
        out = np.full((h, w, 3), 240, np.uint8)               # frame drawn light grey
        out[cy - wy: cy - wy + ch, cx - wx: cx - wx + cw] = img[:ch, :cw]
        return out

    def send(self, inputs):
        self.sent.extend(inputs)
        for i in inputs:
            if i.type == W.INPUT_MOUSE and i.u.mi.dwFlags & W.MOUSEEVENTF_ABSOLUTE:
                self.cursor = W.from_absolute(i.u.mi.dx, i.u.mi.dy, self.vs)
        return len(inputs) if self.send_result is None else self.send_result

    def cursor_pos(self):
        return self.cursor

    def set_cursor_pos(self, x, y):
        self.cursor = (x, y)
        return True

    def self_elevated(self):
        return self.self_is_elevated

    def process_elevated(self, pid):
        return self.elevated.get(pid, False)


ROBLOX_PID = 4242


@pytest.fixture
def api():
    a = FakeApi()
    a.add(FakeWin(10, 111, "explorer", "", (0, 1040, 1920, 40)))                 # taskbar-like strip
    a.add(FakeWin(20, ROBLOX_PID, "RobloxPlayerBeta", "Roblox", (100, 80, 1280, 720)))
    a.add(FakeWin(30, 222, "chrome", "Roblox - Google Chrome", (0, 0, 1900, 1000)))
    a.foreground = 20
    return a


@pytest.fixture
def plat(api):
    return W.WinPlatform(api=api, ocr=None)


def _game(plat) -> WindowInfo:
    w = plat.find_game_window(["Roblox", "RobloxPlayer"])
    assert w is not None
    return w


# --------------------------------------------------------------------------- window
def test_find_game_window_uses_client_rect(plat):
    w = _game(plat)
    assert (w.window_id, w.pid) == (20, ROBLOX_PID)
    assert (w.x, w.y, w.w, w.h) == (100, 80, 1280, 720)
    assert not w.fullscreen


def test_find_skips_minimized_hidden_cloaked_and_tiny(api, plat):
    api.windows[1].minimized = True
    assert plat.find_game_window(["Roblox"]) is None
    api.windows[1].minimized = False
    api.windows[1].cloaked = True
    assert plat.find_game_window(["Roblox"]) is None
    api.windows[1].cloaked = False
    api.add(FakeWin(40, 999, "RobloxPlayerBeta", "Roblox", (0, 0, 120, 90)))       # splash-sized
    assert _game(plat).window_id == 20


def test_explorer_folder_named_roblox_is_not_the_game(api, plat):
    api.add(FakeWin(45, 555, "explorer", "Roblox", (0, 0, 1900, 1000)))
    assert _game(plat).window_id == 20


def test_own_windows_are_skipped_without_reading_titles(api, plat, monkeypatch):
    import os
    api.add(FakeWin(46, os.getpid(), "", "Roblox", (0, 0, 1900, 1000)))
    read = []
    real = api.title
    monkeypatch.setattr(api, "title", lambda h: (read.append(h), real(h))[1])
    assert _game(plat).window_id == 20 and 46 not in read


def test_store_version_uses_the_core_window(api, plat):
    api.windows.pop(1)                                   # no RobloxPlayerBeta
    api.add(FakeWin(70, 888, "ApplicationFrameHost", "Roblox", (100, 50, 1280, 752), store_child=71))
    api.children[71] = (100, 82, 1280, 720)              # below the 32 px drawn title bar
    w = _game(plat)
    assert (w.window_id, w.x, w.y, w.w, w.h) == (70, 100, 82, 1280, 720)


def test_find_prefers_largest_match(api, plat):
    api.add(FakeWin(50, 777, "RobloxPlayerBeta", "Roblox", (0, 0, 1600, 900)))
    assert _game(plat).window_id == 50


def test_fullscreen_detection_per_monitor(api, plat):
    api.monitors = [(0, 0, 1920, 1080), (1920, 0, 2560, 1440)]
    api.windows[1].client = (1920, 0, 2560, 1440)
    assert _game(plat).fullscreen
    api.windows[1].client = (1920, 0, 2560, 1400)
    assert not _game(plat).fullscreen


def test_explicit_title_bar_offset_is_extra(api, plat):
    w = plat.find_game_window(["Roblox"], title_bar_pt=30)
    assert (w.y, w.h) == (110, 690)
    w = plat.find_game_window(["Roblox"], title_bar_pt=-1)
    assert (w.y, w.h) == (80, 720)


def test_is_frontmost(api, plat):
    w = _game(plat)
    assert plat.is_frontmost(w)
    api.foreground = 30
    assert not plat.is_frontmost(w)
    api.foreground = 0
    assert not plat.is_frontmost(w)
    api.add(FakeWin(60, ROBLOX_PID, "RobloxPlayerBeta", "", (300, 300, 200, 100)))  # same process popup
    api.foreground = 60
    assert plat.is_frontmost(w)


def test_point_is_unobscured(api, plat):
    w = _game(plat)
    api.windows = [api.windows[1], api.windows[0], api.windows[2]]     # Roblox in front
    assert plat.point_is_unobscured(w, 500, 400)
    api.windows = [api.windows[2], api.windows[0], api.windows[1]]     # Chrome in front
    assert not plat.point_is_unobscured(w, 500, 400)
    api.windows[0].ex_style = W.WS_EX_TRANSPARENT | W.WS_EX_LAYERED    # click-through overlay
    assert plat.point_is_unobscured(w, 500, 400)


# --------------------------------------------------------------------------- capture
def _paint(api, x, y, w, h, color):
    api.screen[y:y + h, x:x + w] = color


def test_capture_from_screen_when_uncovered(api, plat):
    api.windows = [api.windows[1], api.windows[0], api.windows[2]]
    w = _game(plat)
    _paint(api, 100, 80, 1280, 720, (5, 60, 200))
    _paint(api, 150, 100, 10, 10, (255, 255, 255))
    f = plat.capture(w)
    assert f.image.shape == (720, 1280, 3) and f.scale == 1.0
    assert tuple(f.image[25, 55]) == (255, 255, 255) and tuple(f.image[0, 0]) == (5, 60, 200)
    assert api.grab_calls == 1 and api.print_calls == 0
    sub = plat.capture(w, (50, 20, 30, 40))
    assert sub.image.shape == (40, 30, 3) and tuple(sub.image[0, 0]) == (255, 255, 255)
    assert sub.offset_pt == (50, 20)
    assert sub.to_screen_point(0, 0) == (150, 100)


def test_capture_uses_printwindow_when_covered(api, plat):
    w = _game(plat)                       # Chrome (index 2) is behind; put it in front
    api.windows = [api.windows[2], api.windows[0], api.windows[1]]
    img = np.full((720, 1280, 3), 77, np.uint8)
    img[30, 40] = (1, 2, 3)
    api.window_images[20] = img
    f = plat.capture(w, (40, 30, 10, 10))
    assert api.print_calls == 1 and api.grab_calls == 0
    assert f.image.shape == (10, 10, 3) and tuple(f.image[0, 0]) == (1, 2, 3)


def test_capture_covered_black_printwindow_raises_clear_error(api, plat):
    w = _game(plat)
    api.windows = [api.windows[2], api.windows[0], api.windows[1]]
    api.window_images[20] = np.zeros((720, 1280, 3), np.uint8)
    with pytest.raises(PlatformError, match="covering Roblox"):
        plat.capture(w)


def test_capture_ignores_non_overlapping_and_overlay_windows(api, plat):
    w = _game(plat)
    # A window above Roblox but elsewhere on screen, and a click-through overlay on top of it.
    api.windows = [FakeWin(70, 333, "notepad", "x", (1300, 700, 300, 150), frame=(1300, 700, 300, 150)),
                   FakeWin(80, 444, "overlay", "", (0, 0, 1920, 1080), ex_style=W.WS_EX_TRANSPARENT),
                   api.windows[1], api.windows[0], api.windows[2]]
    plat.capture(w, (0, 0, 200, 200))
    assert api.grab_calls == 1 and api.print_calls == 0
    api.window_images[20] = np.full((720, 1280, 3), 50, np.uint8)
    plat.capture(w)                        # the full window does overlap the notepad window
    assert api.grab_calls == 1 and api.print_calls == 1


def test_invisible_layered_window_is_not_a_cover(api, plat):
    w = _game(plat)
    api.windows = [FakeWin(90, 999, "helper", "", (0, 0, 1920, 1080), alpha0=True)] + api.windows
    plat.capture(w, (0, 0, 50, 50))
    assert api.grab_calls == 1 and api.print_calls == 0


def test_capture_of_closed_or_minimized_window(api, plat):
    w = _game(plat)
    api.windows[1].minimized = True
    with pytest.raises(PlatformError, match="minimized"):
        plat.capture(w)
    api.windows.pop(1)
    with pytest.raises(PlatformError, match="closed"):
        plat.capture(w)


# --------------------------------------------------------------------------- input
def _mouse_flags(api):
    return [i.u.mi.dwFlags for i in api.sent if i.type == W.INPUT_MOUSE]


def test_mouse_move_is_absolute_and_exact(api, plat):
    _game(plat)
    plat.mouse_move(640.4, 360.6)
    assert api.cursor == (640, 361)
    want = W.MOUSEEVENTF_MOVE | W.MOUSEEVENTF_ABSOLUTE | W.MOUSEEVENTF_VIRTUALDESK
    assert _mouse_flags(api) == [want]                  # cursor was elsewhere: one move
    assert plat.cursor_position() == (640.0, 361.0)


def test_mouse_move_onto_current_spot_steps_aside_first(api, plat, monkeypatch):
    waits = []
    plat._sleep = waits.append
    api.cursor = (640, 361)
    plat.mouse_move(640, 361)
    pts = [W.from_absolute(i.u.mi.dx, i.u.mi.dy, api.vs) for i in api.sent]
    assert pts == [(641, 361), (640, 361)] and waits == [plat.APPROACH_WAIT_S]
    api.sent.clear()
    api.cursor = (1919, 5)                              # right edge: step left instead
    plat.mouse_move(1919, 5)
    pts = [W.from_absolute(i.u.mi.dx, i.u.mi.dy, api.vs) for i in api.sent]
    assert pts == [(1918, 5), (1919, 5)] and api.cursor == (1919, 5)


def test_click_records_and_swapped_buttons(api, plat):
    _game(plat)
    plat.mouse_down()
    plat.mouse_up()
    assert _mouse_flags(api) == [W.MOUSEEVENTF_LEFTDOWN, W.MOUSEEVENTF_LEFTUP]
    api.sent.clear()
    api.swapped = True
    plat.mouse_down()
    plat.mouse_up()
    assert _mouse_flags(api) == [W.MOUSEEVENTF_RIGHTDOWN, W.MOUSEEVENTF_RIGHTUP]


def test_keys_are_scan_codes(api, plat):
    _game(plat)
    plat.key_down("e")
    plat.key_up("e")
    ks = [i.u.ki for i in api.sent]
    assert [(k.wScan, k.dwFlags) for k in ks] == [(0x12, W.KEYEVENTF_SCANCODE),
                                                  (0x12, W.KEYEVENTF_SCANCODE | W.KEYEVENTF_KEYUP)]


def test_elevated_roblox_blocks_input_with_clear_message(api, plat):
    _game(plat)
    api.elevated[ROBLOX_PID] = True
    with pytest.raises(PermissionMissing, match="administrator") as ei:
        plat.mouse_down()
    assert ei.value.permission == "accessibility"
    assert plat.permissions().accessibility is False
    plat.mouse_up()                       # release is never refused
    assert _mouse_flags(api) == [W.MOUSEEVENTF_LEFTUP]


def test_elevated_self_is_allowed(api, plat):
    _game(plat)
    api.elevated[ROBLOX_PID] = True
    api.self_is_elevated = True
    plat.mouse_down()
    assert plat.permissions().accessibility is True


def test_unknown_elevation_does_not_block(api, plat):
    _game(plat)
    api.elevated[ROBLOX_PID] = None       # token query refused
    plat.mouse_down()
    p = plat.permissions()
    assert p.accessibility and p.screen_recording and p.input_monitoring and p.all_required()


def test_rejected_sendinput_raises(api, plat):
    _game(plat)
    api.send_result = 0
    with pytest.raises(PermissionMissing):
        plat.mouse_down()


def test_notify_goes_through_handler(plat):
    got = []
    plat.notify("t", "m")                 # no handler: silently ignored
    plat.set_notify_handler(lambda a, b: got.append((a, b)))
    plat.notify("Title", "x" * 500)
    assert got == [("Title", "x" * 300)]


def test_ocr_absent(plat):
    assert not plat.supports_ocr
    with pytest.raises(NotImplementedError):
        plat.ocr(np.zeros((10, 10, 3), np.uint8))


# --------------------------------------------------------------------------- hotkeys
def test_hotkey_listener_dispatch_and_invalid_specs(api):
    lst = W.WinHotkeyListener(api)
    hits = []
    lst._callbacks = {1: lambda: hits.append("stop"), 2: lambda: 1 / 0}
    lst._dispatch(1)
    lst._dispatch(2)                      # exception is logged, not raised
    lst._dispatch(99)
    assert hits == ["stop"]
    assert lst.start({"bogus": lambda: None}) is False
    assert lst.start({"ctrl+option+x": lambda: None, "f12": lambda: None}) is False   # nothing half-registered
    assert lst._thread is None and lst.failed == ["f12"]


def test_default_hotkeys_map_to_ctrl_alt():
    from sfa_macro.config import Profile
    s = Profile(name="x").safety
    for spec in (s.emergency_hotkey, s.pause_hotkey):
        mods, _vk = W.hotkey_to_win(spec)
        assert mods == W.MOD_CONTROL | W.MOD_ALT | W.MOD_NOREPEAT
        parse_hotkey(spec)


# --------------------------------------------------------------------------- engine on the Windows backend
def test_platform_selection(monkeypatch):
    import sfa_macro.platform as P
    monkeypatch.setattr(P.sys, "platform", "win32")
    assert P.platform_unavailable_reason() is None
    assert "Install TFFA Macro.bat" in P.INSTALL_HINT or "install.sh" in P.INSTALL_HINT


def test_windows_modifier_aliases():
    assert W.hotkey_to_win("ctrl+alt+x") == W.hotkey_to_win("ctrl+option+x")
    assert W.hotkey_to_win("win+shift+p") == W.hotkey_to_win("cmd+shift+p")


def test_bare_f12_is_refused_on_windows():
    with pytest.raises(ValueError, match="F12"):
        W.hotkey_to_win("f12")
    W.hotkey_to_win("ctrl+f12")
    W.hotkey_to_win("f8")
