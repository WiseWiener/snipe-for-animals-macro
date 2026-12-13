"""The whole macro (calibration, engine, modules) running on the *Windows*
backend, with the simulated game behind a fake Win32 layer.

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

    # windows
    def _client(self):
        o = self.game.o
        return int(o.window_x), int(o.window_y), int(o.width_pt), int(o.height_pt)

    def top_level_windows(self):
        out = [GAME_HWND] if self.game.window_open else []
        if self.other_window is not None:
            out = [OTHER_HWND] + out if self.other_in_front else out + [OTHER_HWND]
        return out

    def is_window(self, h):
        return h in self.top_level_windows()

    def is_visible(self, h):
        return True

    def is_minimized(self, h):
        return False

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
                self.game.key(name, not (k.dwFlags & W.KEYEVENTF_KEYUP), now)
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


def win_factory(game):
    return W.WinPlatform(api=SimWinApi(game), ocr=None, clock=game.clock)


def perfect_rate(game):
    return sum(r.perfect for r in game.throws) / max(1, len(game.throws))


def clicks_inside_window(api):
    cx, cy, cw, ch = api._client()
    pts = [args for _, kind, args in api.records if kind in ("move", "down", "up")]
    return all(cx <= x < cx + cw and cy <= y < cy + ch for x, y in pts)


@pytest.mark.parametrize("meter_motion", ["triangle", "ease"])
def test_throwing_on_windows_backend(rig_factory, meter_motion):
    # A 1280×720 windowed Roblox at (200, 150) on a 1080p screen.
    rig = rig_factory(platform_factory=win_factory, width_pt=1280, height_pt=720, window_x=200,
                      window_y=150, meter_motion=meter_motion)
    assert rig.meter_cal.marker_seen and rig.meter_cal.marker_moves
    rig.run(90)
    rig.stop()
    api = rig.platform.api
    assert len(rig.game.throws) >= 20
    assert perfect_rate(rig.game) >= 0.9, [r.value for r in rig.game.throws]
    assert rig.engine.stats.get("failures") == 0
    assert clicks_inside_window(api)
    assert api.grabs > 100 and api.prints == 0


def test_training_on_windows_backend(rig_factory):
    rig = rig_factory(platform_factory=win_factory, mode="train", width_pt=1280, height_pt=720,
                      window_x=0, window_y=0)
    rig.profile.general.activity = "train"
    rig.run(120)
    rig.stop()
    g = rig.game
    assert g.bonus_clicks >= 15, (g.bonus_clicks, g.ignored_clicks)
    assert g.ignored_clicks <= 2
    assert clicks_inside_window(rig.platform.api)


def test_window_behind_roblox_is_ignored_and_one_in_front_pauses(rig_factory):
    rig = rig_factory(platform_factory=win_factory, width_pt=1280, height_pt=720, window_x=200, window_y=150)
    api = rig.platform.api
    o = rig.game.o
    mx = int(o.window_x + o.meter_region[0] * o.width_pt) - 20
    my = int(o.window_y + o.meter_region[1] * o.height_pt)
    api.other_window = (mx, my, 300, 200)
    api.other_in_front = False          # overlapping, but behind Roblox
    rig.run(20)
    assert api.prints == 0 and len(rig.game.throws) >= 4
    # The user clicks the other window: it comes to the front and takes focus.
    api.other_in_front = True
    rig.run(5)
    downs = sum(1 for r in api.records if r[1] == "down")
    rig.run(10)
    # Default focus_lost_action is "wait": input is held until Roblox is in front again.
    assert rig.engine.status.value == "Waiting" and rig.engine.state.value == "Roblox not focused"
    assert sum(1 for r in api.records if r[1] == "down") == downs     # no clicks while not in front
    api.other_in_front = False
    n = len(rig.game.throws)
    rig.run(15)
    assert len(rig.game.throws) > n                                    # resumes by itself
    rig.stop()


def test_printwindow_capture_keeps_throwing_when_overlapped(rig_factory):
    """An always-on-top window (not focused) overlapping Roblox's meter."""
    rig = rig_factory(platform_factory=win_factory, width_pt=1280, height_pt=720, window_x=200, window_y=150)
    api = rig.platform.api
    o = rig.game.o
    mx = int(o.window_x + o.meter_region[0] * o.width_pt) - 20
    my = int(o.window_y + o.meter_region[1] * o.height_pt)
    api.other_window = (mx, my, 60, 60)
    api.other_in_front = True
    api.foreground_window = lambda: GAME_HWND            # Roblox keeps keyboard focus
    rig.engine.platform.point_is_unobscured = lambda w, x, y: True   # clicks land on Roblox's centre area
    rig.run(60)
    rig.stop()
    assert api.prints > 50
    assert len(rig.game.throws) >= 12
    assert perfect_rate(rig.game) >= 0.9, [r.value for r in rig.game.throws]


def test_user_mouse_move_pauses_on_windows_backend(rig_factory):
    rig = rig_factory(platform_factory=win_factory, width_pt=1280, height_pt=720, window_x=200, window_y=150)
    rig.run(10)
    rig.platform.api.user_moves_mouse(5, 5)
    rig.run(5)
    assert rig.engine.status.value == "Paused"
    rig.stop()


def test_focus_loss_pauses_on_windows_backend(rig_factory):
    rig = rig_factory(platform_factory=win_factory, width_pt=1280, height_pt=720, window_x=200, window_y=150)
    rig.run(10)
    n = len(rig.game.throws)
    rig.game.focused = False
    rig.run(10, stop_on_pause=False)
    rig.stop()
    assert len(rig.game.throws) <= n + 1


def test_frames_are_one_pixel_per_point(rig_factory):
    rig = rig_factory(platform_factory=win_factory, calibrate_meter=False, width_pt=1280, height_pt=720,
                      window_x=200, window_y=150)
    w = rig.platform.find_game_window(["Roblox"])
    f = rig.platform.capture(w)
    assert f.scale == 1.0 and f.image.shape == (720, 1280, 3)
    assert np.array_equal(f.image, rig.game.render(rig.clock.now()))
