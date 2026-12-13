"""Configuration model, validation and profile persistence.

Profiles are stored as ``profiles/<slug>/profile.json`` plus a ``templates/``
folder of PNG images captured during calibration. Every numeric field has a
documented range and is clamped on load, so a hand-edited or outdated profile
can never produce e.g. a zero-length interval or an unlimited click rate.

Imported profiles are untrusted: archive paths, sizes and images are checked
before anything is written (see :meth:`ProfileStore.import_zip`).
"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any, Optional, get_args, get_origin, get_type_hints

from . import paths

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1


def _rng(lo: float, hi: float, **kw) -> Any:
    """Field metadata helper: numeric range used for clamping."""
    return {"min": lo, "max": hi, **kw}


def _choices(*values: str) -> Any:
    return {"choices": values}


def _items(kind: type, *ranges: tuple[float, float], **kw) -> Any:
    """Field metadata helper for fixed-length numeric lists: one (lo, hi) per item."""
    return {"items": ranges, "item_type": kind, **kw}


def _bare_filename(**kw) -> Any:
    """Field metadata: a plain file name (no folders, no ``..``)."""
    return {"filename": True, **kw}


_WIN_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.IGNORECASE)


def is_bare_filename(name: str) -> bool:
    """A plain file name that stays inside its folder on Windows too: no
    separators, no drive ("C:x.png" is drive-relative), no alternate data
    stream, no reserved device name, no trailing dot or space."""
    return (bool(name) and len(name) <= 120 and name not in (".", "..")
            and not any(c in name for c in '/\\:*?"<>|') and not any(ord(c) < 32 for c in name)
            and not name.endswith((".", " ")) and not _WIN_RESERVED.match(name)
            and Path(name).name == name)


# --------------------------------------------------------------------------- #
# Geometry
# --------------------------------------------------------------------------- #
@dataclass
class Region:
    """Rectangle expressed as fractions (0..1) of the game window content area.

    Fractions keep regions valid when the window is resized, moved, switched to
    full screen or shown on a Retina vs. non-Retina display.
    """

    x: float = 0.0
    y: float = 0.0
    w: float = 1.0
    h: float = 1.0

    def clamped(self) -> "Region":
        x = min(max(self.x, 0.0), 1.0)
        y = min(max(self.y, 0.0), 1.0)
        w = min(max(self.w, 0.0), 1.0 - x)
        h = min(max(self.h, 0.0), 1.0 - y)
        return Region(x, y, w, h)

    def is_valid(self) -> bool:
        r = self.clamped()
        return r.w > 0.002 and r.h > 0.002

    def to_pixels(self, width: int, height: int) -> tuple[int, int, int, int]:
        r = self.clamped()
        x0 = int(round(r.x * width))
        y0 = int(round(r.y * height))
        x1 = int(round((r.x + r.w) * width))
        y1 = int(round((r.y + r.h) * height))
        x1 = max(x1, x0 + 1)
        y1 = max(y1, y0 + 1)
        return x0, y0, min(x1, width) - x0, min(y1, height) - y0

    @staticmethod
    def from_pixels(x: int, y: int, w: int, h: int, width: int, height: int) -> "Region":
        return Region(x / width, y / height, w / width, h / height).clamped()

    def expanded(self, frac: float) -> "Region":
        dx, dy = self.w * frac, self.h * frac
        return Region(self.x - dx, self.y - dy, self.w + 2 * dx, self.h + 2 * dy).clamped()


@dataclass
class TemplateRef:
    """A calibrated reference image (stored next to the profile)."""

    file: str = field(default="", metadata=_bare_filename())   # name inside the profile's templates/
    calib_width: int = field(default=0, metadata=_rng(0, 16384))    # window content size in *pixels*
    calib_height: int = field(default=0, metadata=_rng(0, 16384))
    calib_scale: float = field(default=1.0, metadata=_rng(0.25, 8.0))   # pixels per point at capture time
    region: Optional[Region] = None    # where it was captured (fractions)

    def is_set(self) -> bool:
        return bool(self.file) and self.calib_width > 0 and self.calib_height > 0


# --------------------------------------------------------------------------- #
# Sections
# --------------------------------------------------------------------------- #
@dataclass
class GeneralConfig:
    theme: str = field(default="dark", metadata=_choices("system", "light", "dark"))
    idle_tick_s: float = field(default=0.5, metadata=_rng(0.1, 5.0))
    classify_max_width: int = field(default=960, metadata=_rng(320, 3840))
    log_level: str = field(default="INFO", metadata=_choices("DEBUG", "INFO", "WARNING"))
    notifications: bool = True
    sounds: bool = True
    save_diagnostic_screenshots: bool = True
    window_title_bar_pt: int = field(default=-1, metadata=_rng(-1, 80))  # -1 = automatic
    game_owner_names: list = field(default_factory=lambda: ["Roblox", "RobloxPlayer"],
                                   metadata={"str_items": True})


@dataclass
class SafetyConfig:
    max_clicks_per_sec: float = field(default=2.0, metadata=_rng(0.2, 10.0))
    max_keys_per_sec: float = field(default=4.0, metadata=_rng(0.2, 20.0))
    mouse_override_enabled: bool = True
    mouse_override_px: float = field(default=12.0, metadata=_rng(2.0, 500.0))
    # Inputs (watcher clicks) wait this long after the user last moved the mouse.
    user_idle_before_input_s: float = field(default=5.0, metadata=_rng(0.5, 600.0))
    require_focus: bool = True
    window_missing_grace_s: float = field(default=10.0, metadata=_rng(1.0, 300.0))
    loading_timeout_s: float = field(default=120.0, metadata=_rng(5.0, 1800.0))
    max_consecutive_failures: int = field(default=3, metadata=_rng(1, 100))
    max_errors_per_10min: int = field(default=25, metadata=_rng(1, 1000))
    max_session_minutes: float = field(default=0.0, metadata=_rng(0.0, 10080.0))  # 0 = unlimited
    emergency_hotkey: str = "ctrl+alt+x"
    pause_hotkey: str = "ctrl+alt+p"


@dataclass
class RangeConfig:
    """Training Monitor: reads the Range progress bar at the top of the screen."""

    enabled: bool = True
    region: Optional[Region] = None            # the bar and its text (window fractions)
    calib_width: int = field(default=0, metadata=_rng(0, 16384))   # window size when the region was set
    calib_height: int = field(default=0, metadata=_rng(0, 16384))
    reader: str = field(default="auto", metadata=_choices("auto", "ocr", "bar"))
    sample_interval_s: float = field(default=2.0, metadata=_rng(0.5, 60.0))
    # The bar fill (fallback reader) is the run of this colour from the left end.
    fill_color: Optional[list] = field(default=None,                   # [B, G, R]
                                       metadata=_items(int, (0, 255), (0, 255), (0, 255)))
    fill_tolerance: float = field(default=45.0, metadata=_rng(5.0, 255.0))
    # Where the bar itself lies inside the region, [x0, x1] as fractions of the
    # region width. [0, 1] after a tight manual selection; otherwise learned
    # while OCR reads the bar. The fill reader needs it.
    bar_extent: Optional[list] = field(default=None, metadata=_items(float, (0.0, 1.0), (0.0, 1.0)))
    stall_after_s: float = field(default=90.0, metadata=_rng(10.0, 3600.0))
    # A stall needs this many times the longest normal gap between Range changes.
    stall_gap_factor: float = field(default=3.0, metadata=_rng(1.0, 20.0))
    lost_after_s: float = field(default=60.0, metadata=_rng(5.0, 3600.0))
    rate_window_s: float = field(default=300.0, metadata=_rng(30.0, 3600.0))
    notify_gate: bool = True
    notify_stall: bool = True
    target_range: float = field(default=0.0, metadata=_rng(0.0, 1e30))   # 0 = off
    pause_on_stall: bool = False


@dataclass
class WatcherRule:
    name: str = "Rule"
    enabled: bool = True
    template: TemplateRef = field(default_factory=TemplateRef)
    threshold: float = field(default=0.85, metadata=_rng(0.3, 0.99))
    action: str = field(default="notify", metadata=_choices("notify", "sound", "pause", "click"))
    cooldown_s: float = field(default=30.0, metadata=_rng(1.0, 86400.0))
    check_interval_s: float = field(default=2.0, metadata=_rng(0.2, 600.0))
    search_whole_window: bool = False
    max_actions_per_hour: int = field(default=30, metadata=_rng(1, 3600))


@dataclass
class WatchersConfig:
    enabled: bool = True
    rules: list = field(default_factory=list)   # list[WatcherRule]


@dataclass
class DisconnectConfig:
    enabled: bool = True
    check_interval_s: float = field(default=5.0, metadata=_rng(1.0, 120.0))
    keywords: list = field(default_factory=lambda: ["disconnected", "lost connection", "reconnect",
                                                    "you were kicked", "error code"],
                           metadata={"str_items": True})
    idle_keywords: list = field(default_factory=lambda: ["idle"], metadata={"str_items": True})
    template: TemplateRef = field(default_factory=TemplateRef)      # fallback when OCR missing
    template_threshold: float = field(default=0.8, metadata=_rng(0.3, 0.99))


@dataclass
class Profile:
    name: str = "Default"
    schema: int = SCHEMA_VERSION
    general: GeneralConfig = field(default_factory=GeneralConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    range: RangeConfig = field(default_factory=RangeConfig)
    watchers: WatchersConfig = field(default_factory=WatchersConfig)
    disconnect: DisconnectConfig = field(default_factory=DisconnectConfig)


# --------------------------------------------------------------------------- #
# (De)serialisation with validation
# --------------------------------------------------------------------------- #
_LIST_ITEM_TYPES: dict[tuple[type, str], type] = {(WatchersConfig, "rules"): WatcherRule}


def to_dict(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj):
        return {f.name: to_dict(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, (list, tuple)):
        return [to_dict(v) for v in obj]
    return obj


def _coerce(value: Any, typ: Any, meta: dict, default: Any, path: str) -> Any:
    origin = get_origin(typ)
    args = get_args(typ)
    if origin is Optional or (origin is not None and type(None) in args):
        if value is None:
            return None
        inner = [a for a in args if a is not type(None)][0]
        return _coerce(value, inner, meta, None, path)
    if dataclasses.is_dataclass(typ):
        if not isinstance(value, dict):
            log.warning("config %s: expected object, using defaults", path)
            return typ()
        return from_dict(typ, value, path)
    try:
        if typ is bool:
            if isinstance(value, str):
                v = value.strip().lower() in ("1", "true", "yes", "on")
            else:
                v = bool(value)
        elif typ is int:
            v = int(value)
        elif typ is float:
            v = float(value)
            if v != v:  # NaN
                raise ValueError("NaN")
        elif typ is str:
            v = str(value)
        elif typ is list:
            if not isinstance(value, list):
                raise ValueError("not a list")
            v = list(value)
            if "items" in meta:
                ranges, kind = meta["items"], meta["item_type"]
                if len(v) != len(ranges):
                    raise ValueError(f"needs {len(ranges)} values")
                out = []
                for x, (lo, hi) in zip(v, ranges, strict=True):
                    if isinstance(x, bool) or not isinstance(x, (int, float)):
                        raise ValueError("non-numeric item")
                    x = kind(x)
                    if x != x:
                        raise ValueError("NaN")
                    out.append(kind(min(max(x, lo), hi)))
                v = out
            if meta.get("str_items"):
                v = [str(x) for x in v if isinstance(x, str) and x.strip()]
                if not v:
                    raise ValueError("empty list")
        else:
            v = value
        if meta.get("filename") and v and not is_bare_filename(v):
            raise ValueError("not a plain file name")
    except (TypeError, ValueError, OverflowError):
        log.warning("config %s: invalid value %r, using default", path, value)
        return default
    if "min" in meta and isinstance(v, (int, float)) and not isinstance(v, bool):
        lo, hi = meta["min"], meta["max"]
        if v < lo or v > hi:
            log.warning("config %s: %r out of range [%s, %s], clamped", path, v, lo, hi)
            v = type(v)(min(max(v, lo), hi))
    if "choices" in meta and v not in meta["choices"]:
        log.warning("config %s: %r not one of %s, using default", path, v, meta["choices"])
        return default
    return v


def migrate_profile_data(data: dict) -> dict:
    """Upgrade a saved profile dict from an older schema (returns the same dict)."""
    if isinstance(data, dict):
        data["schema"] = SCHEMA_VERSION
    return data


def from_dict(cls: type, data: dict, path: str = "") -> Any:
    hints = get_type_hints(cls)
    obj = cls()
    for f in dataclasses.fields(cls):
        if f.name not in data:
            continue
        sub = f"{path}.{f.name}" if path else f.name
        default = getattr(obj, f.name)
        value = _coerce(data[f.name], hints[f.name], dict(f.metadata), default, sub)
        item_t = _LIST_ITEM_TYPES.get((cls, f.name))
        if item_t is not None and isinstance(value, list):
            value = [from_dict(item_t, v, f"{sub}[{i}]") for i, v in enumerate(value) if isinstance(v, dict)]
        setattr(obj, f.name, value)
    return obj


def validate_profile(p: Profile) -> list[str]:
    """Cross-field sanity checks. Returns human-readable warnings (empty = fine)."""
    warnings: list[str] = []
    rc = p.range
    if rc.enabled and (rc.region is None or not rc.region.is_valid()):
        warnings.append("The Training Monitor is on but the Range bar has not been calibrated.")
    if rc.enabled and rc.reader == "bar" and not rc.fill_color:
        warnings.append("Range reader is 'bar fill' but no fill colour was sampled.")
    if rc.enabled and rc.reader == "bar" and rc.fill_color and not rc.bar_extent:
        warnings.append("Range reader is 'bar fill': select the region tightly around the bar "
                        "(Calibration → Select region) so the reader knows where the bar ends.")
    for r in p.watchers.rules:
        if r.enabled and not r.template.is_set():
            warnings.append(f"Watcher rule '{r.name}' has no captured image and will be skipped.")
    return warnings


# --------------------------------------------------------------------------- #
# Profile store
# --------------------------------------------------------------------------- #
def slugify(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-.")
    return s[:60] or "profile"


IMPORT_MAX_FILES = 500
IMPORT_MAX_BYTES = 100 * 1024 * 1024
IMPORT_MAX_JSON_BYTES = 1024 * 1024
IMPORT_MAX_IMAGE_SIDE = 8192


def _check_png(data: bytes, name: str) -> None:
    """Refuse anything that is not a decodable PNG of reasonable size."""
    import cv2
    import numpy as np
    if not data.startswith(b"\x89PNG\r\n\x1a\n") or data[12:16] != b"IHDR" or len(data) < 33:
        raise ValueError(f"{name} is not a PNG image")
    # Check the declared size before decoding, so a tiny file that claims to be
    # enormous cannot make the decoder allocate gigabytes.
    w, h = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if not (0 < w <= IMPORT_MAX_IMAGE_SIDE and 0 < h <= IMPORT_MAX_IMAGE_SIDE):
        raise ValueError(f"{name} is too large ({w}x{h})")
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError(f"{name} could not be decoded")
    if max(img.shape[:2]) > IMPORT_MAX_IMAGE_SIDE:
        raise ValueError(f"{name} is too large ({img.shape[1]}x{img.shape[0]})")


def _replace_with_retry(src: str, dst: Path, attempts: int = 8) -> None:
    """``os.replace``, retried briefly: on Windows an antivirus scanner or the
    search indexer can hold the target open for a moment (PermissionError)."""
    for i in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(0.05 * (i + 1))


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=path.suffix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        _replace_with_retry(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class ProfileStore:
    def __init__(self, root: Optional[Path] = None):
        self.last_import_notes: list[str] = []   # watcher rules whose "click" was turned off on import
        self.root = Path(root) if root else paths.profiles_dir()
        self.root.mkdir(parents=True, exist_ok=True)

    def profile_dir(self, name: str) -> Path:
        return self.root / slugify(name)

    def templates_dir(self, name: str) -> Path:
        d = self.profile_dir(name) / "templates"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def list(self) -> list[str]:
        names = []
        for d in sorted(self.root.iterdir()):
            f = d / "profile.json"
            if f.is_file():
                try:
                    names.append(json.loads(f.read_text("utf-8")).get("name") or d.name)
                except (OSError, ValueError):
                    names.append(d.name)
        return names

    def exists(self, name: str) -> bool:
        return (self.profile_dir(name) / "profile.json").is_file()

    def load(self, name: str) -> Profile:
        f = self.profile_dir(name) / "profile.json"
        try:
            data = json.loads(f.read_text("utf-8"))
        except FileNotFoundError:
            p = Profile(name=name)
            self.save(p)
            return p
        except (OSError, ValueError) as e:
            backup = f.with_suffix(".corrupt.json")
            log.error("profile %s unreadable (%s); backed up to %s and reset", name, e, backup)
            shutil.copyfile(f, backup)
            p = Profile(name=name)
            self.save(p)
            return p
        p = from_dict(Profile, migrate_profile_data(data))
        p.name = name
        return p

    def save(self, profile: Profile) -> None:
        _atomic_write(self.profile_dir(profile.name) / "profile.json",
                      json.dumps(to_dict(profile), indent=2, sort_keys=True))

    def delete(self, name: str) -> None:
        d = self.profile_dir(name)
        if d.is_dir() and d.parent == self.root:
            shutil.rmtree(d)

    def copy(self, src: str, dst: str) -> Profile:
        if self.exists(dst):
            raise FileExistsError(dst)
        shutil.copytree(self.profile_dir(src), self.profile_dir(dst))
        p = self.load(dst)
        p.name = dst
        self.save(p)
        return p

    def rename(self, src: str, dst: str) -> Profile:
        if slugify(src) == slugify(dst):
            p = self.load(src)
            p.name = dst
            self.save(p)
            return p
        p = self.copy(src, dst)
        self.delete(src)
        return p

    def export_zip(self, name: str, dest: Path) -> Path:
        dest = str(dest)
        base = dest[:-4] if dest.lower().endswith(".zip") else dest   # make_archive adds ".zip"
        return Path(shutil.make_archive(base, "zip", self.profile_dir(name)))

    def import_zip(self, src: Path, name: Optional[str] = None) -> Profile:
        import zipfile
        with zipfile.ZipFile(src) as zf:
            members = zf.namelist()
            if "profile.json" not in members:
                raise ValueError("archive does not contain profile.json")
            for m in members:   # refuse path traversal
                win = PureWindowsPath(m)
                if m.startswith(("/", "\\")) or win.drive or ".." in Path(m).parts or ".." in win.parts:
                    raise ValueError(f"unsafe path in archive: {m}")
            # A shared profile is untrusted: only a profile and its template images,
            # and a bounded size (a "zip bomb" could otherwise fill the disk).
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if len(infos) > IMPORT_MAX_FILES:
                raise ValueError(f"archive has too many files ({len(infos)})")
            if sum(i.file_size for i in infos) > IMPORT_MAX_BYTES:
                raise ValueError("archive is too large when unpacked")
            wanted = [i for i in infos if i.filename == "profile.json"
                      or (i.filename.startswith("templates/") and i.filename.count("/") == 1
                          and i.filename.lower().endswith(".png"))]
            if zf.getinfo("profile.json").file_size > IMPORT_MAX_JSON_BYTES:
                raise ValueError("profile.json is too large")
            try:
                data = json.loads(zf.read("profile.json").decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as e:
                raise ValueError(f"profile.json is not valid JSON ({e})") from e
            if not isinstance(data, dict):
                raise ValueError("profile.json does not contain a profile")
            for info in wanted:            # every image must really be a sane PNG
                if info.filename != "profile.json":
                    _check_png(zf.read(info), info.filename)
            base_name = str(name or data.get("name") or Path(src).stem)
            target_name, n = base_name, 1
            # Compare by folder (slug): long names are truncated, so a suffix must
            # fit inside the slug or the loop would never find a free name.
            while self.exists(target_name):
                n += 1
                target_name = f"{base_name[:40]} (imported {n})"
                if n > 999:
                    raise ValueError("could not find a free profile name")
            d = self.profile_dir(target_name)
            d.mkdir(parents=True)
            zf.extractall(d, members=wanted)
        p = self.load(target_name)
        p.name = target_name
        # A shared profile cannot switch clicking on by itself: click rules
        # arrive as "notify" until the user chooses "click" (and confirms) here.
        self.last_import_notes = []
        for rule in p.watchers.rules:
            if rule.action == "click":
                rule.action = "notify"
                self.last_import_notes.append(rule.name)
        self.save(p)
        return p


@dataclass
class AppSettings:
    """Application-level settings (not per profile)."""

    last_profile: str = "Default"
    window_geometry: str = ""
    simulate: bool = False

    @classmethod
    def load(cls) -> "AppSettings":
        try:
            return from_dict(cls, json.loads(paths.settings_file().read_text("utf-8")))
        except (OSError, ValueError):
            return cls()

    def save(self) -> None:
        _atomic_write(paths.settings_file(), json.dumps(to_dict(self), indent=2))
