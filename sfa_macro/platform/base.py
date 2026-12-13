"""Operating-system abstraction.

The engine and the feature modules only talk to :class:`Platform`. The real
implementation is :mod:`sfa_macro.platform.windows` (Win32 through ctypes, plus
Windows OCR); :mod:`sfa_macro.platform.sim` is a pixel-level simulator used by
the test-suite and the in-app demo mode.

Coordinate conventions
----------------------
* **Points** – global screen coordinates (origin top-left of the primary
  display). Window bounds and mouse events use points. The Windows backend is
  per-monitor DPI aware, so there one point is one physical pixel.
* **Pixels** – captured image pixels. :class:`Frame` carries the scale and
  converts between the two (and accounts for any downscaling for analysis).
"""
from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np


class PlatformError(RuntimeError):
    pass


class CaptureUnavailable(PlatformError):
    """The window exists but cannot be seen right now (minimized, or covered and
    Windows cannot draw it). The engine waits instead of counting an error."""


class PermissionMissing(PlatformError):
    def __init__(self, permission: str, message: str = ""):
        super().__init__(message or f"permission missing: {permission}")
        self.permission = permission


@dataclass(frozen=True)
class WindowInfo:
    window_id: int
    pid: int
    owner: str
    title: str
    # Content rectangle (title bar removed) in global points.
    x: float
    y: float
    w: float
    h: float
    fullscreen: bool = False

    def contains(self, px: float, py: float, margin: float = 0.0) -> bool:
        return (self.x + margin <= px <= self.x + self.w - margin
                and self.y + margin <= py <= self.y + self.h - margin)

    def frac_to_point(self, fx: float, fy: float) -> tuple[float, float]:
        return self.x + fx * self.w, self.y + fy * self.h

    def same_geometry(self, other: Optional["WindowInfo"]) -> bool:
        return other is not None and (self.x, self.y, self.w, self.h) == (other.x, other.y, other.w, other.h)


@dataclass
class Frame:
    """A captured image of (part of) the game window.

    ``image`` is BGR ``uint8`` (OpenCV convention). ``offset_pt`` is the top-left
    of the captured area relative to the window content origin, in points.
    """

    image: np.ndarray
    window: WindowInfo
    scale: float                       # pixels per point
    offset_pt: tuple[float, float] = (0.0, 0.0)
    timestamp: float = 0.0
    downscale: float = 1.0             # >1 when the image was shrunk after capture

    @property
    def height(self) -> int:
        return int(self.image.shape[0])

    @property
    def width(self) -> int:
        return int(self.image.shape[1])

    @property
    def px_per_pt(self) -> float:
        return self.scale / self.downscale

    def to_screen_point(self, px: float, py: float) -> tuple[float, float]:
        """Image pixel → global screen point."""
        k = self.px_per_pt
        return (self.window.x + self.offset_pt[0] + px / k,
                self.window.y + self.offset_pt[1] + py / k)

    def window_frac_of(self, px: float, py: float) -> tuple[float, float]:
        sx, sy = self.to_screen_point(px, py)
        return (sx - self.window.x) / self.window.w, (sy - self.window.y) / self.window.h


@dataclass
class OcrResult:
    text: str
    # Bounding box in image pixels (x, y, w, h)
    box: tuple[int, int, int, int]
    confidence: float = 1.0


@dataclass
class PermissionStatus:
    accessibility: Optional[bool] = None       # needed to post mouse/keyboard events
    screen_recording: Optional[bool] = None    # needed to see the game window
    input_monitoring: Optional[bool] = None    # needed for the global emergency hotkey
    details: dict = field(default_factory=dict)

    def all_required(self) -> bool:
        return bool(self.accessibility) and bool(self.screen_recording)


class HotkeyListener(abc.ABC):
    @abc.abstractmethod
    def start(self, bindings: dict[str, Callable[[], None]]) -> bool:
        """Begin listening. Returns ``False`` when global hotkeys are unavailable."""

    @abc.abstractmethod
    def stop(self) -> None: ...

    @property
    def active(self) -> bool:
        return False


class Platform(abc.ABC):
    name: str = "abstract"
    is_simulated: bool = False

    # --- window -----------------------------------------------------------
    @abc.abstractmethod
    def find_game_window(self, owner_names: list[str], title_bar_pt: int = -1) -> Optional[WindowInfo]: ...

    @abc.abstractmethod
    def is_frontmost(self, window: WindowInfo) -> bool: ...

    def game_minimized(self, owner_names: list[str]) -> bool:
        """True if the game is running but its window is minimized."""
        return False

    # --- capture ----------------------------------------------------------
    @abc.abstractmethod
    def capture(self, window: WindowInfo,
                rect_pt: Optional[tuple[float, float, float, float]] = None) -> Frame:
        """Capture the window content, or a sub-rectangle given in points relative
        to the content origin. Raises :class:`PermissionMissing` / :class:`PlatformError`."""

    # --- input ------------------------------------------------------------
    @abc.abstractmethod
    def mouse_move(self, x: float, y: float) -> None: ...

    @abc.abstractmethod
    def mouse_down(self) -> None: ...

    @abc.abstractmethod
    def mouse_up(self) -> None: ...

    def point_is_unobscured(self, window: WindowInfo, x: float, y: float) -> bool:
        """False if another application's window covers screen point (x, y)."""
        return True

    @abc.abstractmethod
    def cursor_position(self) -> tuple[float, float]: ...

    @abc.abstractmethod
    def key_down(self, key: str) -> None: ...

    @abc.abstractmethod
    def key_up(self, key: str) -> None: ...

    # --- misc -------------------------------------------------------------
    @abc.abstractmethod
    def permissions(self) -> PermissionStatus: ...

    def request_permissions(self) -> None:  # noqa: B027 - optional hook, no-op by default
        """Trigger the system permission prompts where possible."""

    def open_privacy_settings(self, which: str) -> None:  # noqa: B027 - optional hook
        """Open the relevant System Settings pane."""

    @property
    def supports_ocr(self) -> bool:
        return False

    def ocr(self, image: np.ndarray) -> list[OcrResult]:
        raise NotImplementedError

    def notify(self, title: str, message: str) -> None:  # noqa: B027 - optional hook
        """Post a user notification (best effort)."""

    @abc.abstractmethod
    def hotkey_listener(self) -> HotkeyListener: ...

    def describe(self) -> dict:
        return {"platform": self.name}


# --------------------------------------------------------------------------- #
# Key names → macOS virtual key codes (ANSI layout, from HIToolbox/Events.h)
# --------------------------------------------------------------------------- #
MAC_KEYCODES: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17,
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "equal": 24, "9": 25, "7": 26,
    "minus": 27, "8": 28, "0": 29, "o": 31, "u": 32, "i": 34, "p": 35,
    "return": 36, "enter": 36, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
    "tab": 48, "space": 49, "delete": 51, "backspace": 51, "escape": 53, "esc": 53,
    "command": 55, "cmd": 55, "shift": 56, "capslock": 57, "option": 58, "alt": 58,
    "control": 59, "ctrl": 59,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    "left": 123, "right": 124, "down": 125, "up": 126,
}

# Modifiers are stored with Mac names; "alt" = option and "win" = cmd on Windows.
MODIFIER_NAMES = {"cmd": "cmd", "command": "cmd", "win": "cmd", "windows": "cmd", "super": "cmd",
                  "ctrl": "ctrl", "control": "ctrl",
                  "option": "option", "alt": "option", "opt": "option", "shift": "shift"}


def parse_hotkey(spec: str) -> tuple[frozenset[str], str]:
    """``"ctrl+option+x"`` → (``{"ctrl", "option"}``, ``"x"``). Raises ``ValueError``."""
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    if not parts:
        raise ValueError("empty hotkey")
    *mods, key = parts
    modset = set()
    for m in mods:
        if m not in MODIFIER_NAMES:
            raise ValueError(f"unknown modifier {m!r}")
        modset.add(MODIFIER_NAMES[m])
    if key in MODIFIER_NAMES or key not in MAC_KEYCODES:
        raise ValueError(f"unknown key {key!r}")
    if not modset and not key.startswith("f"):
        raise ValueError("a global hotkey needs at least one modifier (or an F-key)")
    return frozenset(modset), key
