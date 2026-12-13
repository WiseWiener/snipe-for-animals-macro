"""Pixel-level game simulator.

``SimGame`` renders an approximation of the screens the macro cares about —
the Range progress bar with its text, the training dummy with floating "+N"
numbers, the Roblox disconnect message, a loading screen and a pop-up banner —
as real images on any clock. ``SimPlatform`` exposes it through the normal
:class:`Platform` interface so the *real* vision code, modules and engine run
end to end, including the bar-fill reader on actual pixels.

IMPORTANT: this is a model built from community descriptions of the game (see
docs/RESEARCH.md), not the game itself. It verifies the macro's logic, timing
and safety behaviour; it cannot prove that the real game's visuals match.
Real-game behaviour must be verified on Windows against Snipe For Animals.
"""
from __future__ import annotations

import random
import threading
from dataclasses import dataclass, field
from typing import Callable, Optional

import cv2
import numpy as np

from ..clock import Clock
from .base import (CaptureUnavailable, Frame, HotkeyListener, OcrResult, PermissionStatus, Platform,
                   PlatformError, WindowInfo)

FILL_BGR = (70, 205, 95)
TRACK_BGR = (45, 40, 40)
DEFAULT_GATES = [("SAVANNA", 750.0), ("JUNGLE", 3_000.0), ("DESERT", 15_000.0), ("SNOW", 50_000.0),
                 ("SWAMP", 200_000.0), ("DINO", 10_000_000.0)]


@dataclass
class SimOptions:
    width_pt: int = 1280
    height_pt: int = 720
    scale: float = 1.0
    window_x: float = 100.0
    window_y: float = 60.0
    # Range bar (window fractions x, y, w, h)
    bar_rect: tuple = (0.32, 0.035, 0.36, 0.045)
    gates: list = field(default_factory=lambda: list(DEFAULT_GATES))
    start_range: float = 120.0
    per_shot: float = 4.0
    shot_interval_s: float = 0.6
    training: bool = True
    stop_training_at: Optional[float] = None   # seconds after start
    resume_training_at: Optional[float] = None
    # Interruptions
    disconnect_at: Optional[float] = None
    disconnect_idle: bool = True
    reconnect_at: Optional[float] = None       # the player reconnects (dialog disappears)
    popup_at: Optional[float] = None           # "NEW DUMMY UNLOCKED!" banner
    loading_at: Optional[float] = None
    loading_s: float = 4.0
    close_at: Optional[float] = None
    minimize_at: Optional[float] = None
    restore_at: Optional[float] = None
    hide_bar_at: Optional[float] = None        # e.g. a menu opened over the bar
    show_bar_at: Optional[float] = None
    chat_text: Optional[str] = None            # a chat line in the top-left corner
    # OCR behaviour
    ocr_available: bool = True
    ocr_garble: float = 0.0                    # probability a reading is garbled
    ocr_fail: float = 0.0                      # probability nothing is read
    # A persistent digit misread like the one seen in the real game ("288M"
    # read as "488M" for 5–10 s at a time): in each *off + on* seconds, after
    # *off* seconds of correct readings, the first digit of the current Range
    # is read as ``misread[1]`` for *on* seconds when it is ``misread[0]``.
    ocr_misread: Optional[tuple] = None        # e.g. ("2", "4")
    ocr_misread_on_s: float = 8.0
    ocr_misread_off_s: float = 8.0
    ocr_misread_all_images: bool = False       # False: only the colour image is misread, not the black-and-white one
    noise: int = 0
    seed: int = 7


def sim_format(v: float) -> str:
    from ..vision.rangebar import format_range
    return format_range(v)


class SimGame:
    def __init__(self, clock: Clock, opts: Optional[SimOptions] = None):
        self.clock = clock
        self.o = opts or SimOptions()
        self.rng = random.Random(self.o.seed)
        self._lock = threading.RLock()
        self.t0 = clock.now()
        self.range = float(self.o.start_range)
        self.area_index = 0
        self._advance_area()
        self.training = self.o.training
        self.window_open = True
        self.minimized = False
        self.focused = True
        self.disconnected = False
        self.popup_visible = False
        self.bar_hidden = False
        self.loading_until: Optional[float] = None
        self._last_t = self.t0
        self._next_shot = self.t0 + self.o.shot_interval_s
        self._last_shot_t = -1e9
        self.clicks: list[tuple[float, float, float]] = []
        self.popups_closed = 0
        self._bg = self._make_background()

    # ------------------------------------------------------------- geometry
    @property
    def px_w(self) -> int:
        return int(round(self.o.width_pt * self.o.scale))

    @property
    def px_h(self) -> int:
        return int(round(self.o.height_pt * self.o.scale))

    def bar_rect_pt(self) -> tuple[float, float, float, float]:
        x, y, w, h = self.o.bar_rect
        return x * self.o.width_pt, y * self.o.height_pt, w * self.o.width_pt, h * self.o.height_pt

    def popup_rect_pt(self) -> tuple[float, float, float, float]:
        W, H = self.o.width_pt, self.o.height_pt
        return W * 0.33, H * 0.36, W * 0.34, H * 0.12

    # --------------------------------------------------------------- state
    def gate(self) -> tuple[str, float]:
        gates = self.o.gates
        return gates[min(self.area_index, len(gates) - 1)]

    def _advance_area(self) -> None:
        gates = self.o.gates
        while self.area_index < len(gates) - 1 and self.range >= gates[self.area_index][1]:
            self.area_index += 1

    def bar_text(self) -> str:
        area, gate = self.gate()
        return f"{area} {sim_format(self.range)} / {sim_format(gate)}"

    def update(self, t: Optional[float] = None) -> None:
        with self._lock:
            t = self.clock.now() if t is None else t
            if t < self._last_t:
                return
            self._last_t = t
            o, rel = self.o, t - self.t0

            def due(at):
                return at is not None and rel >= at

            if due(o.close_at):
                self.window_open = False
            if due(o.minimize_at) and not due(o.restore_at):
                self.minimized = True
            elif due(o.restore_at):
                self.minimized = False
            if due(o.disconnect_at) and not due(o.reconnect_at):
                if not self.disconnected:
                    self.disconnected = True
                    self.training = False
            elif due(o.reconnect_at) and self.disconnected:
                self.disconnected = False
            self.bar_hidden = due(o.hide_bar_at) and not due(o.show_bar_at)
            if due(o.loading_at) and self.loading_until is None and rel < o.loading_at + o.loading_s:
                self.loading_until = self.t0 + o.loading_at + o.loading_s
            if self.loading_until is not None and t >= self.loading_until:
                self.loading_until = -1.0   # shown once
            if due(o.popup_at) and not self.popups_closed and not self.popup_visible:
                self.popup_visible = True
            if due(o.stop_training_at) and not due(o.resume_training_at):
                self.training = False
            elif due(o.resume_training_at) and not self.disconnected:
                self.training = True
            # Shots at the dummy: each adds Range.
            while self._next_shot <= t:
                if self.training and not self.disconnected:
                    self.range += o.per_shot
                    self._last_shot_t = self._next_shot
                    self._advance_area()
                self._next_shot += o.shot_interval_s

    def click(self, x_pt: float, y_pt: float, t: float) -> None:
        with self._lock:
            self.update(t)
            self.clicks.append((t, x_pt, y_pt))
            px, py, pw, ph = self.popup_rect_pt()
            if self.popup_visible and px <= x_pt <= px + pw and py <= y_pt <= py + ph:
                self.popup_visible = False
                self.popups_closed += 1

    # -------------------------------------------------------------- render
    def _make_background(self) -> np.ndarray:
        h, w = self.px_h, self.px_w
        rng = np.random.default_rng(self.o.seed)
        y = np.linspace(0, 1, h)[:, None]
        sky = np.dstack([200 - 60 * y, 170 - 40 * y, 110 + 20 * y]) * np.ones((1, w, 1))
        img = sky.astype(np.float32)
        ground = int(h * 0.55)
        img[ground:] = (60, 130, 85)
        img += rng.normal(0, 9, img.shape)
        img = np.clip(img, 0, 255).astype(np.uint8)
        s = self.o.scale
        # Practice table and dummy stand
        cv2.rectangle(img, (int(w * 0.45), int(h * 0.62)), (int(w * 0.55), int(h * 0.7)), (40, 70, 120), -1)
        cv2.ellipse(img, (int(w * 0.5), int(h * 0.72)), (int(110 * s), int(26 * s)), 0, 0, 360,
                    (235, 235, 235), max(1, int(2 * s)))
        for _i in range(40):     # trees / scenery
            x0 = int(rng.integers(0, w))
            cv2.circle(img, (x0, ground - int(rng.integers(10, 60) * s)), int(rng.integers(12, 34) * s),
                       (40, int(rng.integers(90, 150)), 50), -1)
        return img

    def _text(self, img, text, org_pt, size, color, outline=True):
        s = self.o.scale
        org = (int(org_pt[0] * s), int(org_pt[1] * s))
        if outline:
            cv2.putText(img, text, org, cv2.FONT_HERSHEY_DUPLEX, size * s, (0, 0, 0),
                        max(1, int(4 * s)), cv2.LINE_AA)
        cv2.putText(img, text, org, cv2.FONT_HERSHEY_DUPLEX, size * s, color, max(1, int(1.6 * s)), cv2.LINE_AA)

    def render(self, t: Optional[float] = None, rect_px: Optional[tuple[int, int, int, int]] = None) -> np.ndarray:
        with self._lock:
            t = self.clock.now() if t is None else t
            self.update(t)
            o, s = self.o, self.o.scale
            W, H = o.width_pt, o.height_pt
            if self.loading_until is not None and self.loading_until > 0:
                img = np.full((self.px_h, self.px_w, 3), 24, np.uint8)
                self._text(img, "Loading...", (W * 0.43, H * 0.5), 0.9, (230, 230, 230), outline=False)
            else:
                img = self._bg.copy()
                # Dummy, flashing while hit
                dx, dy = int(W * 0.5 * s), int(H * 0.5 * s)
                hit = t - self._last_shot_t < 0.25
                cv2.rectangle(img, (dx - int(16 * s), dy - int(60 * s)), (dx + int(16 * s), dy + int(40 * s)),
                              (60, 110, 200) if hit else (70, 120, 160), -1)
                if self.training and hit:
                    self._text(img, f"+{sim_format(o.per_shot)}", (W * 0.52, H * 0.4 - (t - self._last_shot_t) * 80),
                               0.8, (80, 240, 255))
                if not self.bar_hidden:
                    self._draw_bar(img)
                # Left-side HUD buttons
                for i, label in enumerate(("SHOP", "ANIMALS", "INDEX")):
                    y0 = int((H * 0.35 + i * 56) * s)
                    cv2.rectangle(img, (int(14 * s), y0), (int(104 * s), y0 + int(44 * s)), (40, 160, 230), -1)
                    self._text(img, label, (20, H * 0.35 + i * 56 + 29), 0.5, (255, 255, 255))
                if self.popup_visible:
                    px, py, pw, ph = self.popup_rect_pt()
                    cv2.rectangle(img, (int(px * s), int(py * s)), (int((px + pw) * s), int((py + ph) * s)),
                                  (30, 30, 200), -1)
                    cv2.rectangle(img, (int(px * s), int(py * s)), (int((px + pw) * s), int((py + ph) * s)),
                                  (255, 255, 255), max(1, int(3 * s)))
                    self._text(img, "NEW DUMMY UNLOCKED!", (px + pw * 0.08, py + ph * 0.62), 0.9, (255, 255, 255))
                if self.disconnected:
                    img = (img * 0.35).astype(np.uint8)
                    x0, y0, x1, y1 = W * 0.32, H * 0.33, W * 0.68, H * 0.67
                    cv2.rectangle(img, (int(x0 * s), int(y0 * s)), (int(x1 * s), int(y1 * s)), (57, 57, 57), -1)
                    self._text(img, "Disconnected", (x0 + 20, y0 + 40), 0.8, (255, 255, 255), outline=False)
                    reason = ("You have been kicked due to being idle for 20 minutes" if o.disconnect_idle
                              else "Lost connection to the game server, please reconnect")
                    self._text(img, reason[:34], (x0 + 20, y0 + 90), 0.5, (220, 220, 220), outline=False)
                    self._text(img, reason[34:], (x0 + 20, y0 + 112), 0.5, (220, 220, 220), outline=False)
                    self._text(img, "(Error Code: 17)", (x0 + 20, y0 + 140), 0.5, (220, 220, 220), outline=False)
                    for lbl, bx in (("Leave", x0 + 30), ("Reconnect", x0 + (x1 - x0) / 2 + 10)):
                        cv2.rectangle(img, (int(bx * s), int((y1 - 60) * s)),
                                      (int((bx + (x1 - x0) / 2 - 40) * s), int((y1 - 20) * s)), (230, 230, 230), -1)
                        self._text(img, lbl, (bx + 20, y1 - 33), 0.6, (20, 20, 20), outline=False)
            if o.noise:
                n = np.random.default_rng(int(t * 1000) & 0xFFFF).integers(-o.noise, o.noise + 1, img.shape)
                img = np.clip(img.astype(np.int16) + n, 0, 255).astype(np.uint8)
            if rect_px is not None:
                x, y, w, h = rect_px
                img = img[max(0, y):y + h, max(0, x):x + w]
            return np.ascontiguousarray(img)

    def _draw_bar(self, img: np.ndarray) -> None:
        s = self.o.scale
        x, y, w, h = self.bar_rect_pt()
        x0, y0, x1, y1 = int(x * s), int(y * s), int((x + w) * s), int((y + h) * s)
        cv2.rectangle(img, (x0 - 3, y0 - 3), (x1 + 3, y1 + 3), (20, 20, 20), -1)
        cv2.rectangle(img, (x0, y0), (x1, y1), TRACK_BGR, -1)
        _area, gate = self.gate()
        frac = min(1.0, self.range / gate) if gate > 0 else 0.0
        if frac > 0:
            cv2.rectangle(img, (x0, y0), (x0 + max(1, int((x1 - x0) * frac)), y1), FILL_BGR, -1)
        text = self.bar_text()
        (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_DUPLEX, 0.6 * s, max(1, int(1.6 * s)))
        self._text(img, text, ((x0 + (x1 - x0 - tw) / 2) / s, (y0 + (y1 - y0 + th) / 2) / s), 0.6, (255, 255, 255))

    def visible_texts(self) -> list[tuple[str, tuple[float, float, float, float]]]:
        """Texts on screen with their rectangles in window points (for the fake OCR)."""
        with self._lock:
            W, H = self.o.width_pt, self.o.height_pt
            if self.loading_until is not None and self.loading_until > 0:
                return [("Loading...", (W * 0.43, H * 0.46, W * 0.14, H * 0.05))]
            out: list[tuple[str, tuple[float, float, float, float]]] = []
            if not self.bar_hidden:
                x, y, w, h = self.bar_rect_pt()
                out.append((self.bar_text(), (x + w * 0.2, y + h * 0.15, w * 0.6, h * 0.7)))
            for i, label in enumerate(("SHOP", "ANIMALS", "INDEX")):
                out.append((label, (18, H * 0.35 + i * 56 + 12, 80, 22)))
            if self.o.chat_text:
                out.append((self.o.chat_text, (12, H * 0.12, 320, 20)))
            if self.popup_visible:
                px, py, pw, ph = self.popup_rect_pt()
                out.append(("NEW DUMMY UNLOCKED!", (px + pw * 0.08, py + ph * 0.3, pw * 0.84, ph * 0.4)))
            if self.disconnected:
                x0, y0 = W * 0.32, H * 0.33
                reason = ("You have been kicked due to being idle for 20 minutes" if self.o.disconnect_idle
                          else "Lost connection to the game server, please reconnect")
                out += [("Disconnected", (x0 + 20, y0 + 18, 160, 26)),
                        (reason, (x0 + 20, y0 + 74, 400, 44)),
                        ("(Error Code: 17)", (x0 + 20, y0 + 126, 160, 20)),
                        ("Leave", (x0 + 50, H * 0.67 - 52, 60, 22)),
                        ("Reconnect", (W * 0.5 + 30, H * 0.67 - 52, 100, 22))]
            return out


class SimHotkeyListener(HotkeyListener):
    def __init__(self):
        self.bindings: dict[str, Callable[[], None]] = {}
        self._active = False

    def start(self, bindings):
        """Records the bindings (tests call :meth:`press`) but registers nothing
        system-wide, so it reports False: the window falls back to shortcuts that
        work while it is focused, and says so."""
        self.bindings = dict(bindings)
        self._active = False
        return False

    def stop(self):
        self._active = False

    @property
    def active(self) -> bool:
        return self._active

    def press(self, spec: str) -> None:
        cb = self.bindings.get(spec)
        if cb:
            cb()


def _garble(text: str, rng: random.Random) -> str:
    """Typical OCR mistakes: "/" read as "|" or "l", "0" as "O", a digit dropped."""
    choice = rng.randrange(4)
    if choice == 0:
        return text.replace("/", "|")
    if choice == 1:
        return text.replace("0", "O")
    if choice == 2:
        return text.replace("/", "l")
    digits = [i for i, c in enumerate(text) if c.isdigit()]
    if digits:
        i = rng.choice(digits)
        return text[:i] + text[i + 1:]
    return text


class SimPlatform(Platform):
    name = "Simulator"
    is_simulated = True

    def __init__(self, game: SimGame, permissions: Optional[PermissionStatus] = None):
        self.game = game
        self.clock = game.clock
        self._cursor = (game.o.window_x + 5.0, game.o.window_y + 5.0)
        self._perm = permissions or PermissionStatus(True, True, True)
        self.hotkeys = SimHotkeyListener()
        self.input_log: list[tuple[float, str, tuple]] = []
        self.notifications: list[tuple[str, str]] = []
        self.capture_count = 0
        self.ocr_count = 0
        self._mouse_down = False
        self._last_rect_pt: tuple[float, float, float, float] = (0, 0, game.o.width_pt, game.o.height_pt)
        self._rng = random.Random(game.o.seed + 1)

    # window
    def window(self) -> WindowInfo:
        o = self.game.o
        return WindowInfo(1, 4242, "Roblox", "Roblox", o.window_x, o.window_y, o.width_pt, o.height_pt)

    def find_game_window(self, owner_names, title_bar_pt=-1):
        self.game.update()
        if not self.game.window_open or self.game.minimized:
            return None
        return self.window()

    def game_minimized(self, owner_names):
        return self.game.window_open and self.game.minimized

    def is_frontmost(self, window):
        return self.game.window_open and self.game.focused and not self.game.minimized

    # capture
    def capture(self, window, rect_pt=None):
        if not self.game.window_open:
            raise PlatformError("window closed")
        if self.game.minimized:
            raise CaptureUnavailable("the Roblox window is minimized")
        self.capture_count += 1
        s = self.game.o.scale
        if rect_pt is None:
            rect_px, off = None, (0.0, 0.0)
            self._last_rect_pt = (0.0, 0.0, float(self.game.o.width_pt), float(self.game.o.height_pt))
        else:
            ox, oy, w, h = rect_pt
            rect_px = (int(round(ox * s)), int(round(oy * s)), int(round(w * s)), int(round(h * s)))
            off = (ox, oy)
            self._last_rect_pt = (ox, oy, w, h)
        t = self.clock.now()
        img = self.game.render(t, rect_px)
        return Frame(img, window, s, off, t)

    # input
    def _to_window_pt(self, x, y):
        o = self.game.o
        return x - o.window_x, y - o.window_y

    def mouse_move(self, x, y):
        self._cursor = (float(x), float(y))
        self.input_log.append((self.clock.now(), "move", (x, y)))

    def mouse_down(self):
        self._mouse_down = True
        self.input_log.append((self.clock.now(), "down", self._cursor))

    def mouse_up(self):
        if self._mouse_down:
            wx, wy = self._to_window_pt(*self._cursor)
            o = self.game.o
            if 0 <= wx <= o.width_pt and 0 <= wy <= o.height_pt:
                self.game.click(wx, wy, self.clock.now())
        self._mouse_down = False
        self.input_log.append((self.clock.now(), "up", self._cursor))

    def cursor_position(self):
        return self._cursor

    def user_moves_mouse(self, x, y):
        """Test hook: the human grabs the mouse."""
        self._cursor = (float(x), float(y))

    def key_down(self, key):
        self.input_log.append((self.clock.now(), "kdown", (key,)))

    def key_up(self, key):
        self.input_log.append((self.clock.now(), "kup", (key,)))

    # misc
    def permissions(self):
        return self._perm

    @property
    def supports_ocr(self):
        return self.game.o.ocr_available

    def ocr(self, image):
        """Fake OCR: the simulator's texts inside the last captured area, in the
        coordinates of *image* (which may be that capture enlarged for OCR)."""
        self.ocr_count += 1
        if self._rng.random() < self.game.o.ocr_fail:
            return []
        rx, ry, rw, rh = self._last_rect_pt
        kx, ky = image.shape[1] / max(rw, 1e-6), image.shape[0] / max(rh, 1e-6)
        out = []
        for text, (x, y, w, h) in self.game.visible_texts():
            cx, cy = x + w / 2, y + h / 2
            if not (rx <= cx <= rx + rw and ry <= cy <= ry + rh):
                continue
            if self._rng.random() < self.game.o.ocr_garble:
                text = _garble(text, self._rng)
            text = self._misread(text, image)
            out.append(OcrResult(text, (int((x - rx) * kx), int((y - ry) * ky), int(w * kx), int(h * ky))))
        return out

    def _misread(self, text: str, image) -> str:
        o = self.game.o
        if not o.ocr_misread or text != self.game.bar_text():
            return text
        period = o.ocr_misread_on_s + o.ocr_misread_off_s
        if period <= 0 or (self.clock.now() - self.game.t0) % period < o.ocr_misread_off_s:
            return text
        if not o.ocr_misread_all_images and image.ndim == 3 and bool(np.all((image == 0) | (image == 255))):
            return text                       # the black-and-white image is read correctly
        area, _, rest = text.partition(" ")
        src, dst = o.ocr_misread
        if rest.startswith(src):
            return f"{area} {dst}{rest[len(src):]}"
        return text

    def notify(self, title, message):
        self.notifications.append((title, message))

    def hotkey_listener(self):
        return self.hotkeys

    def describe(self):
        return {"platform": self.name, "scale": self.game.o.scale}
