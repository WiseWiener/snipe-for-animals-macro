"""Platform factory."""
from __future__ import annotations

import sys
from typing import Optional

from .base import Frame, Platform, PlatformError, PermissionMissing, WindowInfo  # noqa: F401


def create_platform(simulate: bool = False, sim_options=None, clock=None) -> Platform:
    """Return the Windows backend, or the simulator when *simulate* is set or
    the OS is not Windows (the app then runs in demo mode)."""
    if simulate or sys.platform != "win32":
        from ..clock import RealClock
        from .sim import SimGame, SimOptions, SimPlatform
        game = SimGame(clock or RealClock(), sim_options or SimOptions())
        return SimPlatform(game)
    from .windows import WinPlatform
    return WinPlatform()


def platform_unavailable_reason() -> Optional[str]:
    if sys.platform == "win32":
        return None          # the Windows backend only needs the standard library
    return "This computer is not running Windows, so the app runs in Simulator (demo) mode."
