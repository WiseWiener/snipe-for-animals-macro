# Architecture

## Technology choices

| Need | Choice | Why |
|---|---|---|
| Language | Python 3.12 | Mature computer-vision and GUI libraries; one code base for the app, its simulator and its tests |
| GUI | PySide6 (Qt 6, "Essentials") | Native-looking, DPI-aware, themeable; LGPL; bundles cleanly |
| Vision | OpenCV (headless) + NumPy | Template matching, colour measurement, image preparation; the headless build avoids a second Qt |
| Text recognition | Windows.Media.Ocr (built into Windows 10/11) via `winrt` | On-device, free, no model to ship; reads the Range numbers |
| Capture, input, hotkeys, windows | Win32 through `ctypes` (BitBlt, PrintWindow, SendInput, RegisterHotKey, EnumWindows, DWM) | No native extension to compile, so it is testable on any OS through a fake API layer |
| Packaging | PyInstaller `--onefile --windowed` | A single exe with every library, the icon, version metadata and no console window |
| Build machine | GitHub Actions `windows-latest` | Builds and verifies the exe on real Windows on every push |

Rejected or not needed: C#/.NET (it would mean rewriting the tested vision code); Desktop
Duplication / Windows Graphics Capture (BitBlt and PrintWindow are enough for a
reading every 2 seconds, and need no extra runtime); machine learning (template matching,
colour and OCR are enough for a fixed UI element).

## Layout

```
sfa_macro/
  app.py            entry point: arguments, logging, single instance, --self-test, startup error dialog
  paths.py          %APPDATA% / %LOCALAPPDATA% folders (all writes go here)
  config.py         profiles: validated dataclasses, safe import/export, atomic saves
  calibration.py    find window, auto/manual Range calibration, colour sampling, detection report
  clock.py          real and virtual clocks (tests run hours of game time in seconds)
  core/
    engine.py       worker thread and state machine (see below)
    safety.py       SafeInput: every input goes through it; Control (pause/stop/emergency)
    state.py        game states, engine status, control exceptions
    stats.py        measured counters, CPU/memory, error history
    events.py       thread-safe event bus to the GUI
  modules/          one independent feature each
    range_monitor.py  Training Monitor
    disconnect.py     Disconnect Watch
    watchers.py       Custom watchers
    base.py           FeatureModule interface and ModuleContext
  vision/
    rangebar.py     Range text parsing, OCR line grouping, bar-fill reader, extent learning
    templates.py    multi-scale template matching and the template library
    screen.py       blank/loading screen detection, downscaling
  platform/
    base.py         Platform interface (window, capture, input, OCR, hotkeys, notifications)
    windows.py      Win32 implementation (+ Win32Api seam for testing)
    sim.py          the simulated game and SimPlatform (tests and practice mode)
  gui/              main window (7 pages), widgets, theme, profile binding, smoke test
```

## The engine's loop

Each tick (default every 0.5 s) on its own thread:

1. **Observe:** find the Roblox window. If it is missing, report *No window* or *Minimised*, and stop after the
   grace period. Capture the window, downscaled for analysis.
2. **Classify:** a blank screen means loading. Each module observes and reports a
   state: Disconnected, Watched image on screen, Training, Range not increasing,
   Range bar not visible.
3. **Decide:** modules are asked in priority order whether they want to act
   (Disconnect Watch, then watchers, then the Training Monitor).
4. **Validate:** an action that needs input runs only if inputs are allowed.
   Roblox must be in front and you must have been away from the mouse long
   enough. Otherwise it is skipped (and logged once), and monitoring carries on.
5. **Act** through `SafeInput`, which refuses any point outside the window, any
   point covered by another window, any click when Roblox is not in front, and
   anything over the rate limit. It also detects your own mouse movement.
6. **Confirm:** after a watcher click, the screen is checked again to see that the
   target went away. If not, it counts as a failure.
7. **Continue, retry or pause:** consecutive failures and an error budget pause the app,
   with a diagnostic screenshot saved locally.

Leaving a hold state (disconnected, loading, minimised, no window) restarts the
modules' timers, so time away never counts as a stall.

The **emergency stop** sets a flag that every wait and every input checks, then releases held
buttons and keys from the calling thread. It does not depend on the worker being
responsive. Global hotkeys run on their own message-loop thread.

## Reading the Range bar

- **Text (preferred):** only the calibrated area is captured at full resolution.
  Two versions are tried: the crop enlarged so the text is about 40 px tall, and a
  high-contrast dark-on-light version. OCR words are grouped into lines and parsed:
  `351 / 750`, `2.51M / 10M`, `1,234 / 3K`, decimal commas, suffixes K…Dc, common
  OCR confusions (O→0, l→1), and the area name.
- **Bar fill (fallback):** the run of the sampled fill colour from the bar's left end,
  measured only within the bar's own rows (the text covers the middle).
  Where the bar lies inside the region is either known from a tight manual selection
  or learned from frames where OCR read the value. The reading is scaled to the gate
  OCR last read. A full bar that suddenly empties counts as a new area.
- **Plausibility:** Range never goes down and gates only go up, so a lower value or a
  ×1000 jump must be read twice in a row before it is believed.
- **Measurements:** the rate is computed over the configured window, within one gate,
  and needs at least two changes 20 s apart. The time to the gate is computed from that measured rate.
  The stall threshold is at least the configured minimum and three times the longest
  normal gap between increases.

## Coordinates and DPI

The process is per-monitor DPI-aware, so all Win32 coordinates are physical
pixels and a frame has exactly one pixel per point. Regions and templates are
stored as fractions of the window's *client* area, so moving the window, full
screen, multiple monitors (including negative coordinates) and 100–200% scaling
need no recalibration. A large change of window shape triggers a recalibration
notice. Templates are matched at several scales around the size change.

## Packaging

`scripts/build_exe.ps1` runs PyInstaller in one-file, windowed mode, with:
- the icon (`packaging/icon.ico`, generated by `scripts/make_icon.py`);
- version metadata (`scripts/write_version_info.py`);
- the bundled `gui/icon.png`;
- every `sfa_macro` and `winrt` submodule.

At run time, resources are found through `sys._MEIPASS`. `scripts/verify_exe.ps1` proves the result runs on its own.
