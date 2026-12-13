"""Windows implementation using the Win32 API through :mod:`ctypes` (no extra packages).

* Window discovery: ``EnumWindows``; the game is matched by process name
  (``RobloxPlayerBeta.exe``) or exact window title ("Roblox"). The *client*
  rectangle is used, so the title bar and borders never need guessing.
* Capture: GDI ``BitBlt`` of the game's screen area while nothing covers it
  (fast enough for the 60 fps meter loop). When another window overlaps the
  area, ``PrintWindow(PW_RENDERFULLCONTENT)`` draws just the Roblox window, so
  overlapping windows (including this app during calibration) never pollute the
  image. No permission is needed on Windows.
* Input: ``SendInput`` — the same path a physical mouse and keyboard use. Keys
  are sent as scan codes, which games read more reliably than virtual keys.
* Hotkeys: ``RegisterHotKey`` on a dedicated message-loop thread.
* OCR (optional): the built-in ``Windows.Media.Ocr`` engine through the
  ``winrt`` packages, on-device only. Without them, disconnect detection uses
  a captured template instead.

The process is made per-monitor DPI aware (Qt 6 already does this), so every
coordinate here is a physical pixel: one "point" = one pixel, scale 1.0.

Every Win32 call goes through :class:`Win32Api` so the platform logic can be
unit-tested with a fake on any OS. Structures use fixed-width fields, so their
layout is identical on 64-bit Linux (where the tests run) and 64-bit Windows.
"""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
from typing import Callable, Optional

import numpy as np

from .base import (CaptureUnavailable, Frame, HotkeyListener, OcrResult, PermissionMissing, PermissionStatus,
                   Platform, PlatformError, WindowInfo, parse_hotkey)

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# Fixed-width Win32 types (wintypes.LONG is 64-bit on Linux, so not used)
# --------------------------------------------------------------------------- #
LONG = ctypes.c_int32
DWORD = ctypes.c_uint32
WORD = ctypes.c_uint16
UINT = ctypes.c_uint32
BOOL = ctypes.c_int32
ULONG_PTR = ctypes.c_size_t
HANDLE = ctypes.c_void_p
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t


class RECT(ctypes.Structure):
    _fields_ = [("left", LONG), ("top", LONG), ("right", LONG), ("bottom", LONG)]


class POINT(ctypes.Structure):
    _fields_ = [("x", LONG), ("y", LONG)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", LONG), ("dy", LONG), ("mouseData", DWORD), ("dwFlags", DWORD),
                ("time", DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", WORD), ("wScan", WORD), ("dwFlags", DWORD), ("time", DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", DWORD), ("wParamL", WORD), ("wParamH", WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", DWORD), ("u", _INPUTUNION)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", DWORD), ("biWidth", LONG), ("biHeight", LONG), ("biPlanes", WORD),
                ("biBitCount", WORD), ("biCompression", DWORD), ("biSizeImage", DWORD),
                ("biXPelsPerMeter", LONG), ("biYPelsPerMeter", LONG), ("biClrUsed", DWORD),
                ("biClrImportant", DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", DWORD * 3)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", DWORD)]


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", HANDLE), ("message", UINT), ("wParam", WPARAM), ("lParam", LPARAM),
                ("time", DWORD), ("pt", POINT), ("lPrivate", DWORD)]


class TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", DWORD)]


# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #
INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0001, 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_ABSOLUTE = 0x4000, 0x8000
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE = 0x0001, 0x0002, 0x0008
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
SM_SWAPBUTTON = 23
SRCCOPY = 0x00CC0020
DIB_RGB_COLORS, BI_RGB = 0, 0
PW_CLIENTONLY, PW_RENDERFULLCONTENT = 0x1, 0x2
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT, WS_EX_LAYERED, WS_EX_TOOLWINDOW = 0x20, 0x80000, 0x80
GA_ROOT = 2
LWA_ALPHA = 0x2
MONITOR_DEFAULTTONEAREST = 2
DWMWA_EXTENDED_FRAME_BOUNDS, DWMWA_CLOAKED = 9, 14
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY, TOKEN_ELEVATION_CLASS = 0x0008, 20
WM_HOTKEY, WM_QUIT, WM_USER = 0x0312, 0x0012, 0x0400
PM_NOREMOVE = 0
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
PROCESS_POWER_THROTTLING_CLASS = 4            # PROCESS_INFORMATION_CLASS.ProcessPowerThrottling
PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION = 0x4
ABS_RANGE = 65536

# Roblox's player process on Windows. The Microsoft Store version runs as
# Windows10Universal.exe inside ApplicationFrameHost and is matched by title.
ROBLOX_PROCESS_NAMES = {"robloxplayerbeta", "robloxplayer"}
# Processes whose windows may be matched by title alone. Not every process: a
# File Explorer window open on a folder named "Roblox" is also titled "Roblox".
TITLE_MATCH_PROCESSES = {"", "applicationframehost", "windows10universal"}
STORE_FRAME_PROCESS = "applicationframehost"
ERROR_ACCESS_DENIED = 5

# --------------------------------------------------------------------------- #
# Key tables (same key names as base.MAC_KEYCODES)
# --------------------------------------------------------------------------- #
# Set-1 scan codes; (code, extended)
WIN_SCANCODES: dict[str, tuple[int, bool]] = {
    **{c: (0x02 + i, False) for i, c in enumerate("123456789")}, "0": (0x0B, False),
    **{c: (0x10 + i, False) for i, c in enumerate("qwertyuiop")},
    **{c: (0x1E + i, False) for i, c in enumerate("asdfghjkl")},
    **{c: (0x2C + i, False) for i, c in enumerate("zxcvbnm")},
    "escape": (0x01, False), "esc": (0x01, False), "minus": (0x0C, False), "equal": (0x0D, False),
    # On a Mac keyboard "delete" is Backspace; the Windows equivalent is Backspace too.
    "backspace": (0x0E, False), "delete": (0x0E, False), "tab": (0x0F, False),
    "return": (0x1C, False), "enter": (0x1C, False), "control": (0x1D, False), "ctrl": (0x1D, False),
    "shift": (0x2A, False), "option": (0x38, False), "alt": (0x38, False), "space": (0x39, False),
    "capslock": (0x3A, False), "command": (0x5B, True), "cmd": (0x5B, True),
    **{f"f{i}": (0x3B + i - 1, False) for i in range(1, 11)}, "f11": (0x57, False), "f12": (0x58, False),
    "up": (0x48, True), "left": (0x4B, True), "right": (0x4D, True), "down": (0x50, True),
}

# Virtual-key codes (for RegisterHotKey)
WIN_VK: dict[str, int] = {
    **{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"},
    "escape": 0x1B, "esc": 0x1B, "minus": 0xBD, "equal": 0xBB, "backspace": 0x08, "delete": 0x08,
    "tab": 0x09, "return": 0x0D, "enter": 0x0D, "control": 0x11, "ctrl": 0x11, "shift": 0x10,
    "option": 0x12, "alt": 0x12, "space": 0x20, "capslock": 0x14, "command": 0x5B, "cmd": 0x5B,
    **{f"f{i}": 0x70 + i - 1 for i in range(1, 13)},
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
}

HOTKEY_MODS = {"ctrl": MOD_CONTROL, "option": MOD_ALT, "shift": MOD_SHIFT, "cmd": MOD_WIN}


# --------------------------------------------------------------------------- #
# Pure helpers (unit-tested on every OS)
# --------------------------------------------------------------------------- #
def hotkey_to_win(spec: str) -> tuple[int, int]:
    """``"ctrl+option+x"`` → (``MOD_CONTROL|MOD_ALT|MOD_NOREPEAT``, ``VK_X``). Raises ``ValueError``."""
    mods, key = parse_hotkey(spec)
    if key == "f12" and not mods:
        raise ValueError("Windows reserves F12 on its own for debuggers; add a modifier")
    flags = MOD_NOREPEAT
    for m in mods:
        flags |= HOTKEY_MODS[m]
    return flags, WIN_VK[key]


def to_absolute(x: float, y: float, vscreen: tuple[int, int, int, int]) -> tuple[int, int]:
    """Screen pixel → SendInput absolute coordinates on the virtual desktop.

    Windows maps an absolute coordinate *a* to pixel ``floor(a * size / 65536)``;
    aiming at the pixel centre makes the round trip exact for any desktop size.
    """
    vx, vy, vw, vh = vscreen
    px = min(max(int(round(x)) - vx, 0), vw - 1)
    py = min(max(int(round(y)) - vy, 0), vh - 1)
    return int((px + 0.5) * ABS_RANGE / vw), int((py + 0.5) * ABS_RANGE / vh)


def from_absolute(ax: int, ay: int, vscreen: tuple[int, int, int, int]) -> tuple[int, int]:
    """Inverse of :func:`to_absolute` (Windows' own mapping), used by the tests."""
    vx, vy, vw, vh = vscreen
    return vx + (ax * vw) // ABS_RANGE, vy + (ay * vh) // ABS_RANGE


def bgra_to_bgr(buf: bytes, width: int, height: int) -> np.ndarray:
    """Top-down 32-bit DIB bytes → contiguous BGR image."""
    arr = np.frombuffer(buf, dtype=np.uint8)
    if arr.size < width * height * 4:
        raise PlatformError("captured buffer is smaller than expected")
    return np.ascontiguousarray(arr[: width * height * 4].reshape(height, width, 4)[:, :, :3])


def is_game_window(exe_stem: str, title: str, owner_names: list[str]) -> bool:
    """Match the Roblox player by process name; by exact window title only for
    the Microsoft Store host processes (or when the process name is hidden)."""
    names = {n.strip().lower() for n in owner_names if n.strip()}
    exe = exe_stem.lower()
    if exe in ROBLOX_PROCESS_NAMES or (exe and exe in names):
        return True
    t = title.strip().lower()
    return bool(t) and t in names and exe in TITLE_MATCH_PROCESSES


def rects_intersect(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def is_black(img: np.ndarray) -> bool:
    return img.size == 0 or int(img.max()) < 8


# --------------------------------------------------------------------------- #
# Win32 access layer
# --------------------------------------------------------------------------- #
class Win32Api:  # pragma: no cover - needs Windows
    """Thin, typed wrappers around the Win32 calls the platform needs."""

    def __init__(self):
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        try:
            self.dwmapi = ctypes.WinDLL("dwmapi")
        except OSError:
            self.dwmapi = None
        self._declare()
        self._pid_names: dict[int, str] = {}
        self._gdi_lock = threading.Lock()
        self._dibs: dict[tuple[int, int], tuple] = {}   # (w, h) → (memdc, bitmap, bits_ptr), most recent last

    def _declare(self) -> None:
        u, g, k, a = self.user32, self.gdi32, self.kernel32, self.advapi32
        H = HANDLE
        self.WNDENUMPROC = ctypes.WINFUNCTYPE(BOOL, H, LPARAM)
        sig = {
            (u, "EnumWindows"): (BOOL, [self.WNDENUMPROC, LPARAM]),
            (u, "IsWindowVisible"): (BOOL, [H]),
            (u, "IsWindow"): (BOOL, [H]),
            (u, "IsIconic"): (BOOL, [H]),
            (u, "GetWindowTextLengthW"): (ctypes.c_int, [H]),
            (u, "GetWindowTextW"): (ctypes.c_int, [H, ctypes.c_wchar_p, ctypes.c_int]),
            (u, "GetWindowThreadProcessId"): (DWORD, [H, ctypes.POINTER(DWORD)]),
            (u, "GetClientRect"): (BOOL, [H, ctypes.POINTER(RECT)]),
            (u, "GetWindowRect"): (BOOL, [H, ctypes.POINTER(RECT)]),
            (u, "FindWindowExW"): (H, [H, H, ctypes.c_wchar_p, ctypes.c_wchar_p]),
            (u, "GetLayeredWindowAttributes"): (BOOL, [H, ctypes.POINTER(DWORD), ctypes.POINTER(ctypes.c_ubyte),
                                                       ctypes.POINTER(DWORD)]),
            (u, "ClientToScreen"): (BOOL, [H, ctypes.POINTER(POINT)]),
            (u, "GetForegroundWindow"): (H, []),
            (u, "WindowFromPoint"): (H, [POINT]),
            (u, "GetAncestor"): (H, [H, UINT]),
            (u, "GetWindowLongW"): (LONG, [H, ctypes.c_int]),
            (u, "MonitorFromWindow"): (H, [H, DWORD]),
            (u, "GetMonitorInfoW"): (BOOL, [H, ctypes.POINTER(MONITORINFO)]),
            (u, "GetSystemMetrics"): (ctypes.c_int, [ctypes.c_int]),
            (u, "SendInput"): (UINT, [UINT, ctypes.POINTER(INPUT), ctypes.c_int]),
            (u, "GetCursorPos"): (BOOL, [ctypes.POINTER(POINT)]),
            (u, "SetCursorPos"): (BOOL, [ctypes.c_int, ctypes.c_int]),
            (u, "GetDC"): (H, [H]),
            (u, "ReleaseDC"): (ctypes.c_int, [H, H]),
            (u, "PrintWindow"): (BOOL, [H, H, UINT]),
            (u, "RegisterHotKey"): (BOOL, [H, ctypes.c_int, UINT, UINT]),
            (u, "UnregisterHotKey"): (BOOL, [H, ctypes.c_int]),
            (u, "GetMessageW"): (BOOL, [ctypes.POINTER(MSG), H, UINT, UINT]),
            (u, "PeekMessageW"): (BOOL, [ctypes.POINTER(MSG), H, UINT, UINT, UINT]),
            (u, "PostThreadMessageW"): (BOOL, [DWORD, UINT, WPARAM, LPARAM]),
            (g, "CreateCompatibleDC"): (H, [H]),
            (g, "DeleteDC"): (BOOL, [H]),
            (g, "CreateDIBSection"): (H, [H, ctypes.POINTER(BITMAPINFO), UINT, ctypes.POINTER(ctypes.c_void_p),
                                          H, DWORD]),
            (g, "SelectObject"): (H, [H, H]),
            (g, "DeleteObject"): (BOOL, [H]),
            (g, "BitBlt"): (BOOL, [H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, H,
                                   ctypes.c_int, ctypes.c_int, DWORD]),
            (g, "GdiFlush"): (BOOL, []),
            (k, "OpenProcess"): (H, [DWORD, BOOL, DWORD]),
            (k, "CloseHandle"): (BOOL, [H]),
            (k, "QueryFullProcessImageNameW"): (BOOL, [H, DWORD, ctypes.c_wchar_p, ctypes.POINTER(DWORD)]),
            (k, "GetCurrentProcess"): (H, []),
            (k, "GetCurrentThreadId"): (DWORD, []),
            (a, "OpenProcessToken"): (BOOL, [H, DWORD, ctypes.POINTER(H)]),
            (a, "GetTokenInformation"): (BOOL, [H, ctypes.c_int, ctypes.c_void_p, DWORD, ctypes.POINTER(DWORD)]),
        }
        for (dll, name), (res, args) in sig.items():
            fn = getattr(dll, name)
            fn.restype, fn.argtypes = res, args
        if self.dwmapi is not None:
            self.dwmapi.DwmGetWindowAttribute.restype = LONG
            self.dwmapi.DwmGetWindowAttribute.argtypes = [H, DWORD, ctypes.c_void_p, DWORD]

    # ------------------------------------------------------------------ DPI
    def make_dpi_aware(self) -> None:
        """Per-monitor v2 awareness (Qt 6 normally sets it first; then this is a no-op)."""
        try:
            fn = self.user32.SetProcessDpiAwarenessContext
            fn.restype, fn.argtypes = BOOL, [HANDLE]
            if fn(HANDLE(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)):
                return
        except AttributeError:
            pass
        try:
            ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
        except (OSError, AttributeError):
            try:
                self.user32.SetProcessDPIAware()
            except AttributeError:
                pass

    # -------------------------------------------------------------- windows
    def top_level_windows(self) -> list[int]:
        """Top-level windows, front to back (EnumWindows enumerates in Z order)."""
        out: list[int] = []

        def cb(hwnd, _lp):
            out.append(int(hwnd or 0))
            return True
        self.user32.EnumWindows(self.WNDENUMPROC(cb), 0)
        return out

    def is_window(self, hwnd: int) -> bool:
        return bool(self.user32.IsWindow(hwnd))

    def is_visible(self, hwnd: int) -> bool:
        return bool(self.user32.IsWindowVisible(hwnd))

    def is_minimized(self, hwnd: int) -> bool:
        return bool(self.user32.IsIconic(hwnd))

    def is_cloaked(self, hwnd: int) -> bool:
        """Cloaked windows (other virtual desktops, suspended Store apps) are not on screen."""
        if self.dwmapi is None:
            return False
        val = DWORD(0)
        hr = self.dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(val), ctypes.sizeof(val))
        return hr == 0 and val.value != 0

    def title(self, hwnd: int) -> str:
        n = self.user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        self.user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value

    def pid(self, hwnd: int) -> int:
        pid = DWORD(0)
        self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def process_name(self, pid: int) -> str:
        """Executable name without extension, '' when access is denied."""
        if pid in self._pid_names:
            return self._pid_names[pid]
        name = ""
        h = self.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if h:
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = DWORD(1024)
                if self.kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    name = os.path.splitext(os.path.basename(buf.value))[0]
            finally:
                self.kernel32.CloseHandle(h)
        if name:              # failures are not cached (the pid may be reused)
            if len(self._pid_names) > 256:
                self._pid_names.clear()
            self._pid_names[pid] = name
        return name

    def client_rect(self, hwnd: int) -> Optional[tuple[int, int, int, int]]:
        r = RECT()
        if not self.user32.GetClientRect(hwnd, ctypes.byref(r)):
            return None
        p = POINT(0, 0)
        if not self.user32.ClientToScreen(hwnd, ctypes.byref(p)):
            return None
        return p.x, p.y, r.right - r.left, r.bottom - r.top

    def store_content_window(self, hwnd: int) -> int:
        """The Microsoft Store version's game surface (a CoreWindow child of the
        ApplicationFrameWindow, whose client area includes a drawn title bar)."""
        return int(self.user32.FindWindowExW(hwnd, None, "Windows.UI.Core.CoreWindow", None) or 0)

    def window_rect(self, hwnd: int) -> Optional[tuple[int, int, int, int]]:
        """GetWindowRect: the area PrintWindow renders (includes invisible borders)."""
        r = RECT()
        if not self.user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
        return r.left, r.top, r.right - r.left, r.bottom - r.top

    def fully_transparent(self, hwnd: int) -> bool:
        """A layered window drawn at alpha 0 (invisible helper windows)."""
        if not self.ex_style(hwnd) & WS_EX_LAYERED:
            return False
        key, alpha, flags = DWORD(0), ctypes.c_ubyte(255), DWORD(0)
        if not self.user32.GetLayeredWindowAttributes(hwnd, ctypes.byref(key), ctypes.byref(alpha),
                                                      ctypes.byref(flags)):
            return False          # per-pixel alpha (UpdateLayeredWindow): unknown, assume visible
        return bool(flags.value & LWA_ALPHA) and alpha.value == 0

    def visible_rect(self, hwnd: int) -> Optional[tuple[int, int, int, int]]:
        """Window bounds without Windows 10/11's invisible resize borders."""
        r = RECT()
        ok = False
        if self.dwmapi is not None:
            ok = self.dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r),
                                                   ctypes.sizeof(r)) == 0
        if not ok and not self.user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
        return r.left, r.top, r.right - r.left, r.bottom - r.top

    def ex_style(self, hwnd: int) -> int:
        return int(self.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)) & 0xFFFFFFFF

    def monitor_rect(self, hwnd: int) -> Optional[tuple[int, int, int, int]]:
        mon = self.user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if not mon or not self.user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return None
        r = mi.rcMonitor
        return r.left, r.top, r.right - r.left, r.bottom - r.top

    def foreground_window(self) -> int:
        return int(self.user32.GetForegroundWindow() or 0)

    def root_window_at(self, x: float, y: float) -> int:
        h = self.user32.WindowFromPoint(POINT(int(round(x)), int(round(y))))
        if not h:
            return 0
        return int(self.user32.GetAncestor(h, GA_ROOT) or h)

    def virtual_screen(self) -> tuple[int, int, int, int]:
        m = self.user32.GetSystemMetrics
        return (m(SM_XVIRTUALSCREEN), m(SM_YVIRTUALSCREEN),
                max(1, m(SM_CXVIRTUALSCREEN)), max(1, m(SM_CYVIRTUALSCREEN)))

    def buttons_swapped(self) -> bool:
        return bool(self.user32.GetSystemMetrics(SM_SWAPBUTTON))

    # -------------------------------------------------------------- capture
    MAX_DIBS = 4

    def _ensure_dib(self, w: int, h: int):
        """A cached DIB section per capture size (meter region, full window,
        PrintWindow area...), so alternating sizes don't reallocate every frame."""
        key = (w, h)
        hit = self._dibs.pop(key, None)
        if hit is not None:
            self._dibs[key] = hit            # mark most recently used
            return hit
        while len(self._dibs) >= self.MAX_DIBS:
            self._delete_dib(self._dibs.pop(next(iter(self._dibs))))
        screen = self.user32.GetDC(None)
        try:
            memdc = self.gdi32.CreateCompatibleDC(screen)
            bmi = BITMAPINFO()
            hdr = bmi.bmiHeader
            hdr.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            hdr.biWidth, hdr.biHeight = w, -h          # negative height: top-down rows
            hdr.biPlanes, hdr.biBitCount, hdr.biCompression = 1, 32, BI_RGB
            bits = ctypes.c_void_p()
            bmp = self.gdi32.CreateDIBSection(memdc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
            if not bmp or not bits.value:
                self.gdi32.DeleteDC(memdc)
                raise PlatformError("could not allocate a capture bitmap")
            self.gdi32.SelectObject(memdc, bmp)
        finally:
            self.user32.ReleaseDC(None, screen)
        entry = (memdc, bmp, bits.value)
        self._dibs[key] = entry
        return entry

    def _delete_dib(self, entry) -> None:
        memdc, bmp, _ = entry
        self.gdi32.DeleteDC(memdc)
        self.gdi32.DeleteObject(bmp)

    def grab_screen(self, x: int, y: int, w: int, h: int) -> np.ndarray:
        with self._gdi_lock:
            memdc, _bmp, bits = self._ensure_dib(w, h)
            screen = self.user32.GetDC(None)
            err = 0
            try:
                ok = self.gdi32.BitBlt(memdc, 0, 0, w, h, screen, x, y, SRCCOPY)
                if not ok:
                    err = ctypes.get_last_error()
            finally:
                self.user32.ReleaseDC(None, screen)
            if not ok:
                raise PlatformError(f"screen capture failed (BitBlt error {err})")
            self.gdi32.GdiFlush()
            return bgra_to_bgr(ctypes.string_at(bits, w * h * 4), w, h)

    def print_window(self, hwnd: int, w: int, h: int) -> Optional[np.ndarray]:
        """Render the whole window (its GetWindowRect area, w×h) even when other
        windows cover it. The caller crops the client area out of it."""
        with self._gdi_lock:
            memdc, _bmp, bits = self._ensure_dib(w, h)
            ctypes.memset(bits, 0, w * h * 4)
            if not self.user32.PrintWindow(hwnd, memdc, PW_RENDERFULLCONTENT):
                return None
            self.gdi32.GdiFlush()
            return bgra_to_bgr(ctypes.string_at(bits, w * h * 4), w, h)

    def close(self) -> None:
        with self._gdi_lock:
            while self._dibs:
                self._delete_dib(self._dibs.popitem()[1])

    # ---------------------------------------------------------------- input
    def send(self, inputs: list[INPUT]) -> int:
        arr = (INPUT * len(inputs))(*inputs)
        return int(self.user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)))

    def cursor_pos(self) -> tuple[int, int]:
        p = POINT()
        if not self.user32.GetCursorPos(ctypes.byref(p)):
            raise PlatformError("GetCursorPos failed (secure desktop or locked screen?)")
        return p.x, p.y

    def set_cursor_pos(self, x: int, y: int) -> bool:
        return bool(self.user32.SetCursorPos(x, y))

    # ------------------------------------------------------------ elevation
    def _token_elevated(self, process_handle, denied_means_elevated: bool = False) -> Optional[bool]:
        tok = HANDLE()
        if not self.advapi32.OpenProcessToken(process_handle, TOKEN_QUERY, ctypes.byref(tok)):
            # A normal process may query the token of another normal process of the
            # same user; for an elevated one Windows refuses. Treat that as elevated.
            if denied_means_elevated and ctypes.get_last_error() == ERROR_ACCESS_DENIED:
                return True
            return None
        try:
            te = TOKEN_ELEVATION()
            size = DWORD(0)
            if not self.advapi32.GetTokenInformation(tok, TOKEN_ELEVATION_CLASS, ctypes.byref(te),
                                                     ctypes.sizeof(te), ctypes.byref(size)):
                return None
            return bool(te.TokenIsElevated)
        finally:
            self.kernel32.CloseHandle(tok)

    def self_elevated(self) -> Optional[bool]:
        return self._token_elevated(self.kernel32.GetCurrentProcess())

    def process_elevated(self, pid: int) -> Optional[bool]:
        h = self.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return None
        try:
            return self._token_elevated(h, denied_means_elevated=True)
        finally:
            self.kernel32.CloseHandle(h)


# --------------------------------------------------------------------------- #
# Input record builders (pure; the tests check the exact records)
# --------------------------------------------------------------------------- #
def mouse_input(flags: int, dx: int = 0, dy: int = 0) -> INPUT:
    i = INPUT(type=INPUT_MOUSE)
    i.u.mi = MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
    return i


def key_input(key: str, up: bool) -> INPUT:
    entry = WIN_SCANCODES.get(key.lower())
    if entry is None:
        raise PlatformError(f"unknown key {key!r}")
    code, extended = entry
    flags = KEYEVENTF_SCANCODE | (KEYEVENTF_EXTENDEDKEY if extended else 0) | (KEYEVENTF_KEYUP if up else 0)
    i = INPUT(type=INPUT_KEYBOARD)
    i.u.ki = KEYBDINPUT(wVk=0, wScan=code, dwFlags=flags, time=0, dwExtraInfo=0)
    return i


# --------------------------------------------------------------------------- #
# Global hotkeys
# --------------------------------------------------------------------------- #
class WinHotkeyListener(HotkeyListener):
    """``RegisterHotKey`` on its own thread. All-or-nothing: if any hotkey is
    taken by another program, none are kept, so the in-app shortcuts take over
    for all of them (never half global, half local)."""

    def __init__(self, api):
        self.api = api
        self._thread: Optional[threading.Thread] = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._ok = False
        self._callbacks: dict[int, Callable[[], None]] = {}
        self.failed: list[str] = []

    @property
    def active(self) -> bool:
        return self._ok

    def start(self, bindings: dict[str, Callable[[], None]]) -> bool:
        self.stop()
        regs: list[tuple[int, int, int, str]] = []
        self._callbacks = {}
        for n, (spec, cb) in enumerate(bindings.items(), start=1):
            try:
                mods, vk = hotkey_to_win(spec)
            except ValueError as e:
                # All-or-nothing here too: one unusable hotkey sends every binding
                # to the in-app shortcuts rather than silently losing it.
                log.error("hotkey %r cannot be registered on Windows: %s", spec, e)
                self.failed = [spec]
                return False
            regs.append((n, mods, vk, spec))
            self._callbacks[n] = cb
        if not regs:
            return False
        self._ready.clear()
        self.failed = []
        self._thread = threading.Thread(target=self._run, args=(regs,), name="hotkeys", daemon=True)
        self._thread.start()
        if not self._ready.wait(2.0):
            log.warning("hotkey thread did not start in time; using in-app shortcuts")
            self.stop()
            return False
        return self._ok

    def _dispatch(self, hotkey_id: int) -> None:
        cb = self._callbacks.get(hotkey_id)
        if cb is None:
            return
        try:
            cb()
        except Exception:  # noqa: BLE001
            log.exception("hotkey callback failed")

    def _run(self, regs) -> None:  # pragma: no cover - needs Windows
        u = self.api.user32
        msg = MSG()
        # Create the message queue and publish the thread id before anything can
        # signal readiness, so stop() can always post WM_QUIT.
        u.PeekMessageW(ctypes.byref(msg), None, WM_USER, WM_USER, PM_NOREMOVE)
        self._thread_id = int(self.api.kernel32.GetCurrentThreadId())
        done = []
        for hid, mods, vk, spec in regs:
            if u.RegisterHotKey(None, hid, mods, vk):
                done.append(hid)
            else:
                self.failed.append(spec)
        if self.failed:
            log.warning("global hotkey(s) %s are used by another program; using in-app shortcuts instead",
                        ", ".join(self.failed))
            for hid in done:
                u.UnregisterHotKey(None, hid)
            self._ok = False
            self._ready.set()
            return
        self._ok = True
        self._ready.set()
        try:
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    self._dispatch(int(msg.wParam))
        finally:
            for hid in done:
                u.UnregisterHotKey(None, hid)
            self._ok = False

    def stop(self) -> None:
        t = self._thread
        if t is not None:
            end = time.monotonic() + 2.0
            while t.is_alive() and time.monotonic() < end:
                if self._thread_id:
                    self.api.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
                t.join(0.1)
            if t.is_alive():
                log.warning("hotkey thread did not stop")
            self._thread = None
            self._thread_id = 0
        self._ok = False


# --------------------------------------------------------------------------- #
# OCR (optional; Windows.Media.Ocr through the winrt packages)
# --------------------------------------------------------------------------- #
class WinOcr:  # pragma: no cover - needs Windows with the winrt packages
    MAX_FAILURES = 3

    def __init__(self):
        from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.security.cryptography import CryptographicBuffer
        self._fmt = BitmapPixelFormat.BGRA8
        self._bitmap = SoftwareBitmap
        self._buffer = CryptographicBuffer
        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            from winrt.windows.globalization import Language
            engine = OcrEngine.try_create_from_language(Language("en-US"))
        if engine is None:
            raise RuntimeError("no OCR language pack is installed")
        self._engine = engine
        self._max_dim = int(getattr(OcrEngine, "max_image_dimension", 2600) or 2600)
        self._failures = 0

    @property
    def usable(self) -> bool:
        return self._failures < self.MAX_FAILURES

    def recognize(self, image: np.ndarray) -> list[OcrResult]:
        import asyncio

        import cv2
        h, w = image.shape[:2]
        k = min(1.0, self._max_dim / float(max(h, w)))
        src = cv2.resize(image, (max(1, int(w * k)), max(1, int(h * k))), interpolation=cv2.INTER_AREA) \
            if k < 1.0 else image
        sh, sw = src.shape[:2]
        bgra = cv2.cvtColor(src, cv2.COLOR_BGR2BGRA)
        try:
            buf = self._buffer.create_from_byte_array(bgra.tobytes())
            bmp = self._bitmap.create_copy_from_buffer(buf, self._fmt, sw, sh)

            async def go():
                return await self._engine.recognize_async(bmp)
            result = asyncio.run(go())
        except Exception:  # noqa: BLE001
            self._failures += 1
            log.warning("Windows OCR failed (%d/%d)", self._failures, self.MAX_FAILURES, exc_info=True)
            return []
        self._failures = 0
        out = []
        for line in result.lines:
            rects = [wd.bounding_rect for wd in line.words]
            if not rects:
                continue
            x0 = min(r.x for r in rects)
            y0 = min(r.y for r in rects)
            x1 = max(r.x + r.width for r in rects)
            y1 = max(r.y + r.height for r in rects)
            out.append(OcrResult(text=str(line.text),
                                 box=(int(x0 / k), int(y0 / k), int((x1 - x0) / k), int((y1 - y0) / k))))
        return out


def _set_timer_resolution(on: bool) -> bool:  # pragma: no cover - needs Windows
    """1 ms timer resolution for this process.

    Windows' default sleep/wait granularity is ~15.6 ms, which would make the
    meter sampling uneven and throws land late. (Since Windows 10 2004 this
    setting only affects this process.)
    """
    try:
        winmm = ctypes.WinDLL("winmm")
        fn = winmm.timeBeginPeriod if on else winmm.timeEndPeriod
        fn.restype, fn.argtypes = UINT, [UINT]
        ok = fn(1) == 0
    except (OSError, AttributeError):
        return False
    if on:
        # Windows 11 ignores the request while this app's windows are hidden
        # behind Roblox, unless the process opts out of timer throttling.
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            state = (DWORD * 3)(1, PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION, 0)  # version, mask, state
            k32.GetCurrentProcess.restype = HANDLE
            k32.SetProcessInformation.restype = BOOL
            k32.SetProcessInformation.argtypes = [HANDLE, ctypes.c_int, ctypes.c_void_p, DWORD]
            k32.SetProcessInformation(k32.GetCurrentProcess(), PROCESS_POWER_THROTTLING_CLASS,
                                      ctypes.byref(state), ctypes.sizeof(state))
        except (OSError, AttributeError):
            pass              # older Windows 10: no throttling to opt out of
    return ok


# --------------------------------------------------------------------------- #
# Platform
# --------------------------------------------------------------------------- #
class WinPlatform(Platform):
    name = "Windows"

    ELEVATION_RECHECK_S = 5.0
    APPROACH_WAIT_S = 0.03      # about two frames at 60 fps
    DARK_LIMIT = 8

    def __init__(self, api=None, ocr=None, clock=None):
        self._timer_period = False
        if api is None:  # pragma: no cover - needs Windows
            api = Win32Api()
            api.make_dpi_aware()
            # No 1 ms timer resolution: monitoring samples every few hundred ms, and
            # the default timer keeps power use and CPU wake-ups low.
        self.api = api
        # Frame timestamps must come from the engine's clock (RealClock = perf_counter).
        self._now = clock.now if clock is not None else time.perf_counter
        self._sleep = clock.wait if clock is not None else time.sleep
        self._mouse_is_down = False
        self._elev_cache: dict[int, tuple[float, Optional[bool]]] = {}
        self._self_elevated: Optional[bool] = None
        self._last_game_pid = 0
        self._notify_handler: Optional[Callable[[str, str], None]] = None
        self._ocr = ocr
        if self._ocr is None and api is not None and isinstance(api, Win32Api):  # pragma: no cover
            try:
                self._ocr = WinOcr()
            except Exception as e:  # noqa: BLE001 - optional feature
                log.info("Windows OCR unavailable (%s); disconnect detection uses a template instead", e)

    # ------------------------------------------------------------------ window
    def find_game_window(self, owner_names: list[str], title_bar_pt: int = -1) -> Optional[WindowInfo]:
        api = self.api
        best = None
        best_area = 0
        own = os.getpid()
        for hwnd in api.top_level_windows():
            if not hwnd or not api.is_visible(hwnd) or api.is_minimized(hwnd) or api.is_cloaked(hwnd):
                continue
            pid = api.pid(hwnd)
            if pid == own:
                # Reading our own windows' titles sends them a message, which
                # blocks while the GUI thread waits for this (engine) thread.
                continue
            title = api.title(hwnd)
            exe = api.process_name(pid)
            if not is_game_window(exe, title, owner_names):
                continue
            # Microsoft Store version: the game surface is a child CoreWindow; the
            # frame window's client area also contains a drawn title bar.
            surface = api.store_content_window(hwnd) if exe.lower() == STORE_FRAME_PROCESS else 0
            rect = api.client_rect(surface or hwnd)
            if rect is None:
                continue
            x, y, w, h = rect
            if w < 200 or h < 150:
                continue
            if w * h > best_area:
                best_area = w * h
                best = (hwnd, pid, title, x, y, w, h)
        if best is None:
            return None
        hwnd, pid, title, x, y, w, h = best
        mon = api.monitor_rect(hwnd)
        fullscreen = mon is not None and all(abs(a - b) <= 1 for a, b in zip((x, y, w, h), mon, strict=True))
        # The client rect already excludes the title bar; an explicit value is an
        # extra offset for unusual setups (e.g. a game-drawn top bar).
        extra = max(0, title_bar_pt)
        self._last_game_pid = pid
        return WindowInfo(window_id=hwnd, pid=pid, owner=api.process_name(pid) or "Roblox", title=title,
                          x=float(x), y=float(y + extra), w=float(w), h=float(h - extra), fullscreen=fullscreen)

    def game_minimized(self, owner_names: list[str]) -> bool:
        api = self.api
        own = os.getpid()
        for hwnd in api.top_level_windows():
            if not hwnd or not api.is_minimized(hwnd) or api.pid(hwnd) == own:
                continue
            if is_game_window(api.process_name(api.pid(hwnd)), api.title(hwnd), owner_names):
                return True
        return False

    def is_frontmost(self, window: WindowInfo) -> bool:
        fg = self.api.foreground_window()
        if not fg:
            return False
        return fg == window.window_id or self.api.pid(fg) == window.pid

    # ----------------------------------------------------------------- capture
    def _covering_window(self, window: WindowInfo, rect: tuple[float, float, float, float]) -> Optional[int]:
        """First other-process window above the game that overlaps *rect* (screen pixels)."""
        api = self.api
        for hwnd in api.top_level_windows():            # front to back
            if hwnd == window.window_id:
                return None
            if not api.is_visible(hwnd) or api.is_minimized(hwnd) or api.is_cloaked(hwnd):
                continue
            # Click-through overlays (game bars, FPS counters) are not drawn as covers.
            if api.ex_style(hwnd) & WS_EX_TRANSPARENT:
                continue
            if api.pid(hwnd) == window.pid or api.fully_transparent(hwnd):
                continue
            vr = api.visible_rect(hwnd)
            if vr is not None and vr[2] > 0 and vr[3] > 0 and rects_intersect(vr, rect):
                return hwnd
        return None

    def capture(self, window: WindowInfo, rect_pt=None) -> Frame:
        api = self.api
        if not api.is_window(window.window_id):
            raise PlatformError("the Roblox window was closed")
        if api.is_minimized(window.window_id):
            raise CaptureUnavailable("the Roblox window is minimized")
        ox, oy, cw, ch = rect_pt if rect_pt else (0.0, 0.0, window.w, window.h)
        sx, sy = int(round(window.x + ox)), int(round(window.y + oy))
        w, h = max(1, int(round(cw))), max(1, int(round(ch)))
        cover = self._covering_window(window, (sx, sy, w, h))
        t0 = self._now()
        if cover is None:
            img = api.grab_screen(sx, sy, w, h)
            t1 = self._now()
        else:
            wr = api.window_rect(window.window_id)
            if wr is None:
                raise PlatformError("the Roblox window was closed")
            full = api.print_window(window.window_id, wr[2], wr[3])
            t1 = self._now()
            # The rendered image's origin is the window rect's origin.
            cx, cy = sx - wr[0], sy - wr[1]
            img = None if full is None else np.ascontiguousarray(full[max(0, cy): cy + h, max(0, cx): cx + w])
            if img is None or is_black(img):
                title = "untitled" if api.pid(cover) == os.getpid() else (api.title(cover) or "untitled")
                raise CaptureUnavailable(f"another window ({title}) is covering Roblox and Windows could not "
                                         "draw Roblox behind it. Move it aside or bring Roblox to the front.")
            if img.shape[0] != h or img.shape[1] != w:
                raise PlatformError("capture area lies outside the Roblox window")
        return Frame(image=img, window=window, scale=1.0, offset_pt=(ox, oy), timestamp=(t0 + t1) / 2)

    def point_is_unobscured(self, window: WindowInfo, x: float, y: float) -> bool:
        root = self.api.root_window_at(x, y)
        return root == window.window_id or (root != 0 and self.api.pid(root) == window.pid)

    # ------------------------------------------------------------------- input
    def _elevation_blocks_input(self, pid: int) -> bool:
        """Windows silently drops input sent from a normal app to an elevated one (UIPI)."""
        if not pid:
            return False
        if self._self_elevated is None:
            self._self_elevated = bool(self.api.self_elevated())
        if self._self_elevated:
            return False
        now = time.monotonic()
        hit = self._elev_cache.get(pid)
        if hit is None or now - hit[0] > self.ELEVATION_RECHECK_S:
            hit = (now, self.api.process_elevated(pid))
            self._elev_cache = {pid: hit}
        return hit[1] is True

    def _check_input_allowed(self) -> None:
        if self._elevation_blocks_input(self._last_game_pid):
            raise PermissionMissing("accessibility",
                                    "Roblox appears to be running as administrator, so Windows blocks clicks "
                                    "from this app. Start Roblox normally (not 'Run as administrator').")

    def _send(self, inputs: list[INPUT]) -> None:
        sent = self.api.send(inputs)
        if sent != len(inputs):
            raise PermissionMissing("accessibility",
                                    "Windows rejected the simulated input (another program or the secure "
                                    "desktop is blocking it).")

    def mouse_move(self, x: float, y: float) -> None:
        self._check_input_allowed()
        vs = self.api.virtual_screen()
        tx, ty = int(round(x)), int(round(y))
        ax, ay = to_absolute(tx, ty, vs)
        flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
        # Roblox updates button hover state from movement it sees in a frame. A
        # move onto the spot the cursor already occupies is no movement, so first
        # step one pixel aside and let a frame pass. Moves are absolute (no
        # pointer acceleration).
        if self.api.cursor_pos() == (tx, ty):
            nx, ny = to_absolute(tx + (1 if tx + 1 < vs[0] + vs[2] else -1), ty, vs)
            self._send([mouse_input(flags, nx, ny)])
            self._sleep(self.APPROACH_WAIT_S)
        self._send([mouse_input(flags, ax, ay)])
        cur = self.api.cursor_pos()
        if cur != (tx, ty):          # rounding or a clipped cursor: place it exactly
            self.api.set_cursor_pos(tx, ty)

    def _button_flags(self) -> tuple[int, int]:
        # SendInput's "left" means the physical left button; with swapped buttons
        # that is the secondary click, so send the right button instead.
        if self.api.buttons_swapped():
            return MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
        return MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP

    def mouse_down(self) -> None:
        self._check_input_allowed()
        self._send([mouse_input(self._button_flags()[0])])
        self._mouse_is_down = True

    def mouse_up(self) -> None:
        # Never refused: releasing a held button must always be attempted.
        try:
            self._send([mouse_input(self._button_flags()[1])])
        finally:
            self._mouse_is_down = False

    def cursor_position(self) -> tuple[float, float]:
        x, y = self.api.cursor_pos()
        return float(x), float(y)

    def key_down(self, key: str) -> None:
        self._check_input_allowed()
        self._send([key_input(key, up=False)])

    def key_up(self, key: str) -> None:
        self._send([key_input(key, up=True)])

    # ------------------------------------------------------------- permissions
    def permissions(self) -> PermissionStatus:
        st = PermissionStatus()
        st.screen_recording = True          # Windows has no screen-capture permission
        st.input_monitoring = True          # RegisterHotKey needs no permission
        blocked = self._elevation_blocks_input(self._last_game_pid)
        st.accessibility = not blocked
        st.details = {"self_elevated": self._self_elevated, "game_elevated": blocked}
        return st

    # --------------------------------------------------------------------- OCR
    @property
    def supports_ocr(self) -> bool:
        return self._ocr is not None and self._ocr.usable

    def ocr(self, image: np.ndarray) -> list[OcrResult]:
        if self._ocr is None:
            raise NotImplementedError
        return self._ocr.recognize(image)

    # ------------------------------------------------------------------- other
    def set_notify_handler(self, fn: Optional[Callable[[str, str], None]]) -> None:
        """The GUI shows Windows notifications through its tray icon."""
        self._notify_handler = fn

    def notify(self, title: str, message: str) -> None:
        if self._notify_handler is not None:
            try:
                self._notify_handler(title[:100], message[:300])
            except Exception:  # noqa: BLE001
                log.debug("notification failed", exc_info=True)

    def hotkey_listener(self) -> HotkeyListener:
        return WinHotkeyListener(self.api)

    def describe(self) -> dict:
        import platform as _p
        return {"platform": self.name, "windows": _p.version(), "release": _p.release(),
                "arch": _p.machine(), "virtual_screen": self.api.virtual_screen(), "ocr": self.supports_ocr,
                "python": sys.version.split()[0]}

    def close(self) -> None:
        close = getattr(self.api, "close", None)
        if close:
            close()
        if self._timer_period:  # pragma: no cover - needs Windows
            _set_timer_resolution(False)
            self._timer_period = False
