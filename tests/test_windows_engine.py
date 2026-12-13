"""The whole macro (calibration, engine, modules) running on the *Windows*
backend, with the simulated game behind a fake Win32 layer (and a fake OCR).

The fake answers Win32 queries from the simulator: EnumWindows sees a
"RobloxPlayerBeta" window, BitBlt/PrintWindow return the rendered game, and
SendInput records are decoded (absolute coordinates, button flags, scan codes)
and delivered to the game. This exercises every WinPlatform code path the
engine uses, with Windows' coordinate conventions (1 point = 1 pixel).
"""
from __future__ import annotations

import numpy as np
import pytest

from sfa_macro.platform import windows as W

GAME_HWND, GAME_PID = 0x20, 4242
OTHER_HWND, OTHER_PID = 0x30, 777
SCAN_TO_KEY = {}
for _name, (_code, _ext) in W.WIN_SCANCODES.items():
    SCAN_TO_KEY.setdefault((_code, _ext), _name)


class SimWinApi:
    def __init__(self, game, screen=(0, 0, 1920, 1080)):
        self.game = game
        self.vs = screen
        self.cursor = (game.o.window_x + 5, game.o.window_y + 5)
        self.left_down = False
        self.other_window = None            # (x, y, w, h) of another app's window above Roblox
        self.other_in_front = False
        self.records: list[tuple[float, str, tuple]] = []
        self.grabs = 0
        self.prints = 0
        self.last_grab = (0, 0, 1, 1)

    # windows
    def _client(self):
        o = self.game.o
        return int(o.window_x), int(o.window_y), int(o.width_pt), int(o.height_pt)

    def top_level_windows(self):
        self.game.update(self.game.clock.now())       # the simulated game moves on with time
        out = [GAME_HWND] if self.game.window_open else []
        if self.other_window is not None:
            out = [OTHER_HWND] + out if self.other_in_front else out + [OTHER_HWND]
        return out

    def is_window(self, h):
        return h in self.top_level_windows()

    def is_visible(self, h):
        return True

    def is_minimized(self, h):
        return h == GAME_HWND and self.game.minimized

    def is_cloaked(self, h):
        return False

    def title(self, h):
        return "Roblox" if h == GAME_HWND else "Notepad"

    def pid(self, h):
        return GAME_PID if h == GAME_HWND else OTHER_PID if h == OTHER_HWND else 0

    def process_name(self, pid):
        return "RobloxPlayerBeta" if pid == GAME_PID else "notepad"

    def client_rect(self, h):
        return self._client() if h == GAME_HWND else self.other_window

    def visible_rect(self, h):
        return self.client_rect(h)

    def ex_style(self, h):
        return 0

    def monitor_rect(self, h):
        return self.vs

    def foreground_window(self):
        if self.other_in_front:
            return OTHER_HWND
        return GAME_HWND if (self.game.window_open and self.game.focused) else 0

    def root_window_at(self, x, y):
        for h in self.top_level_windows():
            r = self.client_rect(h)
            if r and r[0] <= x < r[0] + r[2] and r[1] <= y < r[1] + r[3]:
                return h
        return 0

    def virtual_screen(self):
        return self.vs

    def buttons_swapped(self):
        return False

    # capture
    def grab_screen(self, x, y, w, h):
        self.grabs += 1
        self.last_grab = (x, y, w, h)
        cx, cy, _, _ = self._client()
        img = self.game.render(self.game.clock.now(), (x - cx, y - cy, w, h))
        assert img.shape[:2] == (h, w)
        return img

    def window_rect(self, h):
        x, y, w, hh = self._client()
        return x - 8, y - 31, w + 16, hh + 39

    def fully_transparent(self, h):
        return False

    def store_content_window(self, h):
        return 0

    def print_window(self, h, w, hh):
        self.prints += 1
        wx, wy, ww, wh = self.window_rect(h)
        assert (ww, wh) == (w, hh)
        out = np.full((hh, w, 3), 240, np.uint8)
        cx, cy, cw, ch = self._client()
        out[cy - wy: cy - wy + ch, cx - wx: cx - wx + cw] = self.game.render(self.game.clock.now())
        return out

    # input
    def send(self, inputs):
        now = self.game.clock.now()
        for i in inputs:
            if i.type == W.INPUT_MOUSE:
                f = i.u.mi.dwFlags
                if f & W.MOUSEEVENTF_ABSOLUTE:
                    self.cursor = W.from_absolute(i.u.mi.dx, i.u.mi.dy, self.vs)
                    self.records.append((now, "move", self.cursor))
                if f & W.MOUSEEVENTF_LEFTDOWN:
                    self.left_down = True
                    self.records.append((now, "down", self.cursor))
                if f & W.MOUSEEVENTF_LEFTUP:
                    if self.left_down:
                        cx, cy, cw, ch = self._client()
                        wx, wy = self.cursor[0] - cx, self.cursor[1] - cy
                        if 0 <= wx <= cw and 0 <= wy <= ch:
                            self.game.click(wx, wy, now)
                    self.left_down = False
                    self.records.append((now, "up", self.cursor))
            else:
                k = i.u.ki
                assert k.dwFlags & W.KEYEVENTF_SCANCODE
                name = SCAN_TO_KEY[(k.wScan, bool(k.dwFlags & W.KEYEVENTF_EXTENDEDKEY))]
                self.records.append((now, "key", (name,)))
        return len(inputs)

    def cursor_pos(self):
        return self.cursor

    def set_cursor_pos(self, x, y):
        self.cursor = (x, y)
        return True

    def self_elevated(self):
        return False

    def process_elevated(self, pid):
        return False

    # test hook
    def user_moves_mouse(self, x, y):
        self.cursor = (int(x), int(y))


class FakeWinOcr:
    """Answers like Windows.Media.Ocr would for the area the platform last
    grabbed from the screen (the image may be that grab enlarged)."""

    usable = True

    def __init__(self, api):
        self.api = api

    def recognize(self, image):
        gx, gy, gw, gh = self.api.last_grab
        cx, cy, _, _ = self.api._client()
        rx, ry = gx - cx, gy - cy
        kx, ky = image.shape[1] / gw, image.shape[0] / gh
        out = []
        for text, (x, y, w, h) in self.api.game.visible_texts():
            mx, my = x + w / 2, y + h / 2
            if rx <= mx <= rx + gw and ry <= my <= ry + gh:
                out.append(W.OcrResult(text, (int((x - rx) * kx), int((y - ry) * ky), int(w * kx), int(h * ky))))
        return out


def win_factory(game):
    return W.WinPlatform(api=SimWinApi(game), ocr=None, clock=game.clock)


def win_ocr_factory(game):
    api = SimWinApi(game)
    return W.WinPlatform(api=api, ocr=FakeWinOcr(api), clock=game.clock)


def clicks_inside_window(api):
    cx, cy, cw, ch = api._client()
    pts = [args for _, kind, args in api.records if kind in ("move", "down", "up")]
    return all(cx <= x < cx + cw and cy <= y < cy + ch for x, y in pts)


WIN = dict(width_pt=1280, height_pt=720, window_x=200, window_y=150)


def test_frames_are_one_pixel_per_point(rig_factory):
    rig = rig_factory(platform_factory=win_factory, calibrate=False, **WIN)
    w = rig.platform.find_game_window(["Roblox"])
    f = rig.platform.capture(w)
    assert f.scale == 1.0 and f.image.shape == (720, 1280, 3)
    assert np.array_equal(f.image, rig.game.render(rig.clock.now()))
    sub = rig.platform.capture(w, (100, 50, 200, 40))            # a region capture
    assert sub.image.shape == (40, 200, 3)
    assert rig.platform.api.last_grab == (300, 200, 200, 40)


def test_monitoring_with_ocr_on_windows_backend(rig_factory):
    rig = rig_factory(platform_factory=win_ocr_factory, start_range=600, **WIN)
    assert rig.cal.reading is not None and rig.cal.reading.gate == 750
    rig.run(120)
    rig.stop()
    info = rig.engine.stats.snapshot()["info"]["range"]
    assert info["source"] == "ocr" and rig.engine.stats.get("gates") == 1
    assert info["rate_per_min"] == pytest.approx(400, rel=0.1)
    assert rig.platform.api.records == []                          # observation only
    assert rig.platform.api.prints == 0                            # unobstructed: screen grabs


def test_bar_reader_on_windows_backend(rig_factory):
    from sfa_macro import calibration as cal
    from sfa_macro.config import Region
    rig = rig_factory(platform_factory=win_factory, calibrate=False, **WIN)
    frame = rig.platform.capture(rig.platform.find_game_window(["Roblox"]))
    c = cal.manual_range_region(rig.platform, rig.profile, frame, Region(*rig.game.o.bar_rect))
    cal.apply_range_calibration(rig.profile, c)
    bx, by, bw, bh = rig.game.o.bar_rect
    rig.profile.range.fill_color = cal.sample_color(frame, int((bx + 0.01) * 1280), int((by + bh * 0.2) * 720))
    rig.run(60)
    rig.stop()
    info = rig.engine.stats.snapshot()["info"]["range"]
    assert info["source"] == "bar"
    assert info["fraction"] == pytest.approx(rig.game.range / 750, abs=0.04)


def _popup_rule(rig):
    from sfa_macro import calibration as cal
    from sfa_macro.config import Region, WatcherRule
    rig.game.popup_visible = True
    w = rig.platform.find_game_window(["Roblox"])
    px, py, pw, ph = rig.game.popup_rect_pt()
    ref = cal.save_template(rig.library, "popup", [rig.platform.capture(w)], Region(px / 1280, py / 720,
                                                                                    pw / 1280, ph / 720))
    rig.game.popup_visible = False
    rig.profile.watchers.rules.append(WatcherRule(name="Popup", template=ref, action="click", cooldown_s=5,
                                                  check_interval_s=1))


def test_click_watcher_on_windows_backend(rig_factory):
    rig = rig_factory(platform_factory=win_ocr_factory, popup_at=15, **WIN)
    _popup_rule(rig)
    rig.run(40)
    rig.stop()
    api = rig.platform.api
    assert rig.game.popups_closed == 1
    assert clicks_inside_window(api)
    assert sum(1 for r in api.records if r[1] == "down") == 1


def test_no_click_when_another_window_is_in_front(rig_factory):
    rig = rig_factory(platform_factory=win_ocr_factory, popup_at=15, **WIN)
    _popup_rule(rig)
    api = rig.platform.api
    api.other_window = (250, 200, 300, 200)
    api.other_in_front = True                                    # the user is using another app
    rig.run(40)
    assert rig.game.popups_closed == 0
    assert not [r for r in api.records if r[1] == "down"]
    assert rig.engine.stats.get("readings_ok") > 10              # still monitoring
    api.other_in_front = False
    rig.run(20)
    rig.stop()
    assert rig.game.popups_closed == 1 and clicks_inside_window(api)


def test_click_refused_where_another_window_overlaps_the_target(rig_factory):
    """Roblox is focused, but an always-on-top window covers the popup: no click through it."""
    rig = rig_factory(platform_factory=win_ocr_factory, popup_at=15, **WIN)
    _popup_rule(rig)
    api = rig.platform.api
    px, py, pw, ph = rig.game.popup_rect_pt()
    api.other_window = (int(200 + px), int(150 + py), int(pw), int(ph))
    api.other_in_front = True
    api.foreground_window = lambda: GAME_HWND
    rig.run(40)
    rig.stop()
    assert rig.game.popups_closed == 0
    assert not [r for r in api.records if r[1] == "down"]


def test_minimized_on_windows_backend(rig_factory):
    from sfa_macro.core.state import GameState
    rig = rig_factory(platform_factory=win_ocr_factory, minimize_at=20, restore_at=60, **WIN)
    rig.run(40)
    assert rig.engine.state == GameState.MINIMIZED and rig.engine.is_alive()
    rig.run(40)
    rig.stop()
    assert rig.engine.state == GameState.TRAINING
