"""Filesystem locations (Windows AppData conventions, with an override for tests).

Everything the app writes goes under these folders; nothing is written next to
the executable, so it runs from any folder (including Downloads).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from . import APP_NAME

ENV_OVERRIDE = "SFA_MACRO_HOME"
_ENV_OVERRIDE = ENV_OVERRIDE


def app_support_dir() -> Path:
    override = os.environ.get(_ENV_OVERRIDE)
    if override:
        base = Path(override)
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")) / APP_NAME
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "snipe-for-animals-macro"
    base.mkdir(parents=True, exist_ok=True)
    return base


def profiles_dir() -> Path:
    p = app_support_dir() / "profiles"
    p.mkdir(parents=True, exist_ok=True)
    return p


def logs_dir() -> Path:
    override = os.environ.get(_ENV_OVERRIDE)
    if override:
        p = Path(override) / "logs"
    elif sys.platform == "win32":
        p = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / APP_NAME / "Logs"
    else:
        p = app_support_dir() / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def diagnostics_dir() -> Path:
    p = logs_dir() / "diagnostics"
    p.mkdir(parents=True, exist_ok=True)
    return p


def settings_file() -> Path:
    return app_support_dir() / "settings.json"
