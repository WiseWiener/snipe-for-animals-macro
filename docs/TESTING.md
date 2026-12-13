# Testing and QA report

Three kinds of evidence are kept separate here:

| Kind | Where it ran | What it proves |
|---|---|---|
| **Real Windows, built exe** | GitHub Actions `windows-latest` (Windows Server 2025, build 26100), every push | The single exe runs alone, its libraries and resources load, and Windows capture, hotkeys and OCR work |
| **Automated tests** | The same Windows machine, plus Linux during development | The logic: parsing, vision, the state machine, safety rules, profiles, GUI |
| **Simulator** | Inside the tests and the practice mode | Behaviour against a *model* of the game built from guides and the player's description |

**Nothing has been run against the real Snipe For Animals game yet.** A simulator
result does not show that the app works with the real game's screen.

## 1. Executable verification (real Windows)

`scripts/verify_exe.ps1`, run by the workflow on each build:

| Step | Result |
|---|---|
| The exe is copied **alone** into an empty temporary folder | done |
| Python is removed from `PATH`, and `PYTHONPATH`/`PYTHONHOME` are cleared | done |
| The app's AppData folders are deleted first, so first-launch creation is tested | done |
| `--self-test` exit code 0; the report says it ran frozen (from the exe) | pass |
| Libraries load (numpy 2.5.5, OpenCV 5.1.0, PySide6 6.12.1, psutil 7.2.2) | pass |
| Bundled icon loads from the exe's own temporary folder | pass |
| Data folders `%APPDATA%\Snipe for Animals Macro\profiles` and `%LOCALAPPDATA%\Snipe for Animals Macro\Logs` created | pass |
| Simulated monitoring produces readings | pass |
| Emergency stop: engine thread ends 0.5 ms after the call | pass |
| Windows capture (GDI BitBlt) returns an image | pass |
| A global hotkey registers (RegisterHotKey) | pass |
| Windows.Media.Ocr reads a rendered `SAVANNA 351 / 750` and it parses to 351 / 750 | pass |
| `--smoke-test` exit code 0: the real window opens (1040×700); the icon loads; all 7 pages; auto-calibration and monitoring in the simulator; emergency stop (0.02 s); light and dark themes; statistics table; clean shutdown | pass |
| Nothing written next to the exe | pass |
| SHA-256 computed and published (`SHA256.txt`) | done |

**On the user's own Windows PC (2026-12-13), version 1.0.0** (exe SHA-256 `F88C8D22…FD432`),
from the diagnostics the user exported:

| Check | Result |
|---|---|
| The exe opens after the SmartScreen prompt | pass |
| Roblox found: a 2560×1417 window at (0, 23), i.e. a maximised window on a 1440p screen | pass |
| Auto-calibration found the Range bar, and Windows OCR read it: `265M / 750M` | pass |
| Monitoring ran about 2 minutes and Range rose about 18M a minute | pass |
| **Sample fill colour…** | **failed**: crashed (`SelectDialog` had no `picked_pixel`). Fixed in 1.0.1, with a test |
| Stable Range value | **failed**: OCR sometimes read the leading "2" as "4" for 5–10 s (288M as 488M), and the monitor flipped between the two. Fixed in 1.0.1 (§4) |

**Version 1.0.1 on the same PC** (second diagnostics zip):

| Check | Result |
|---|---|
| **Sample fill colour…** | pass: colour `[67, 89, 237]` (blue, green, red) saved |
| Monitoring for about 10 minutes, 598M → 750M | pass: no flipping between values |
| One misread (`725M` read as `25M`) | ignored, as designed; its bar image was saved |
| Gate passed at 750M | pass: one "next area unlocked" alert; the next gate read as **3B** |

The saved image (now `tests/data/real_bar_725M_of_750M.png`) is the first real picture of the bar:
white letters with a thick black outline on a red bar. The thresholded image the app made
from it kept the outlines, so the letters were hollow and Windows OCR read nothing from it.
1.0.2 adds a first OCR image made from the white letter fill only (solid dark letters on white).
A test checks that this image splits into the bar's nine letters. On Windows (CI), another test
runs real Windows OCR on the real picture and checks that it reads `725M / 750M`.

Not yet checked on that PC: hotkeys in Roblox, a stall, a menu over the bar, minimise,
other window modes, a disconnect.

The CI machine is not a physical desktop: no GPU, a 1024×768 screen, and no Roblox. The checks
that need the real game are in §5.

## 2. Measured performance (real Windows, from the exe's self-test)

| Measurement | Value |
|---|---|
| Monitoring the simulator at 1080p with default settings: CPU | **1.2 % of one core** |
| App memory (RSS) during that run | **75.5 MB** |
| Capture of a 600×60 region (the Range bar) | 18.2 ms |
| Capture of the full 1024×768 screen | 20.8 ms |
| Windows OCR on the enlarged bar image | 12.9 ms |

These come from a virtual machine without a GPU, so captures there are probably
slower than on a desktop PC. The simulator run's CPU figure excludes real screen captures.

With default settings the app does, each second, two window captures (scaled
down for analysis), plus one bar capture and up to two OCR calls every 2 seconds.
**Calculated** from the measured times above (not measured as one run), that is
about 55–70 ms of work per second, roughly 5–7 % of one core on that VM. Raise
*Check the screen every* (Settings → Capture and performance) to lower it.

Memory stayed flat during the tests. Logs are capped (2 MB × 5 files), as are diagnostic
screenshots (last 50) and in-memory histories (fixed-length deques).

## 3. Automated test suite

`python -m pytest`: **211 tests** (one runs only on Windows: real Windows OCR on the real bar picture), all passing on Linux, and on Windows in CI for each push. `ruff` reports no issues.

| File | Covers |
|---|---|
| `test_real_bar.py` | The real game's bar picture: the solid-text image keeps the nine letters whole; Windows OCR reads it as `725M / 750M` (Windows only) |
| `test_rangebar.py` | Range text parsing (9 formats, 8 non-readings), display step, OCR line grouping, region expansion, bar fill (7 fill levels, noise and JPEG artefacts, colour not at the left end), extent learning |
| `test_monitor.py` | Calibration; rate within 10%; gate and new-area alert; target alert once; stall detected and recovered; pause on stall; hidden bar; garbled/failed OCR (no reading goes backwards or ahead); the real game's digit misread (stretches, a session that starts on the misread, a real jump accepted late, a misread fixed by the second OCR image, conflict images saved); bar-fill reader (tight selection, OCR → bar handover, area change without OCR, no guessing); disconnect (one alert, no click); minimise; close; watchers (hourly cap, click inside window only, waits while the user moves the mouse, needs Roblox in front, pause); emergency stop; detection report |
| `test_windows_engine.py` | Real `WinPlatform` code over a fake Win32 layer: 1 pixel per point, region capture coordinates, OCR monitoring, bar reader, watcher click with `SendInput` decoding, no click when another app is in front or covers the target, minimised |
| `test_windows_platform.py` | Win32 structures, absolute coordinate mapping (multi-monitor, negative origins), window discovery (Explorer folder named "Roblox" ignored), elevation detection, PrintWindow fallback, hotkey parsing and registration (all-or-nothing), bare F12 refused |
| `test_safety.py` | Rate limits, refusal outside the window or when not focused, user override, halt, key release on interruption, release from another thread |
| `test_config.py` | Round-trip, clamping, invalid types, list fields, unsafe file names (incl. `C:x.png`, streams, `CON`), CRUD, corrupt profile backup, import hardening (traversal, Windows paths, fake/oversized PNGs, bad JSON, zip bombs, file count), atomic writes |
| `test_gui.py` | Offscreen real window: pages, calibrate/start/emergency stop, fill-colour sampling by clicking, theme, profile actions incl. a refused import, identical hotkeys, hotkey press → emergency stop, diagnostics zip contents, Windows-backend window |
| `test_app.py` | The self-test passes; the smoke test passes and uses its own data folder |

The simulator renders the game scene, Range bar, dummy, pop-up, disconnect dialog
and loading screen, with options for noise and OCR errors. It runs on a virtual
clock, so hours of game time take seconds.

## 4. Audit

Before release, I reviewed the code and an independent reviewer checked the game-facing
modules, the engine, the safety layer, profile import and the startup code. Every
finding below was fixed and has a regression test.

**Found while testing:**
- The bar-fill reader read 0% inside an auto-calibrated region, because the region is wider than the bar.
- The text drawn over the bar cut the fill reading short.
- After the first fill reading, every later one was rejected, because its scale changed.
- A template file name such as `C:x.png` (drive-relative on Windows) passed the folder check.
- A tiny PNG could claim enormous dimensions and be decoded before its size was checked.
- `35l/750` (OCR misreading 1 as l before the slash) was not parsed.
- The practice simulator would have overwritten the real game's calibration.

**Found by the independent review:**
1. One wildly wrong OCR reading (e.g. a lost decimal point, `2.51M` read as `251M`)
   was accepted, then locked the monitor on it. It also fired a false "gate reached" alert and
   blocked the real one. A reading that does not follow from the last value is now
   held back (in 1.0.1 the rule was made stricter; see below).
2. One misread gate number (`352/7500`) gave a false "New area unlocked". A new gate
   is now believed only once the Range has reached the old one.
3. In bar-fill mode, a covered bar read as 0%. That could look like a new area, and
   "Range bar not visible" never fired. Now a bar without fill counts as unreadable, and an
   emptied bar must be seen three times in a row.
4. One long unreadable stretch could delay stall alerts by half an hour. Gaps that span
   unreadable time no longer count, and the stall threshold is capped at ten times
   the configured minimum.
5. Mouse use long before a watcher click cancelled that click and still used up its
   cooldown. Now the cursor is re-anchored once you have been idle, and the cooldown is
   used up only by a click that actually happens. Small slow movements now add up
   towards the "user is using the mouse" threshold.
6. Imported profiles could carry absurd calibration sizes, a possible multi-gigabyte
   allocation. They are now clamped. Imported "click" rules arrive as "notify",
   so a shared profile cannot switch clicking on without your consent.
7. Disconnect keywords also matched chat text ("brb reconnecting"). Only the middle of
   the window, where Roblox shows its dialog, is read now.
8. The simulator claimed its hotkeys were global. It now says they are window-only.

**Found in real use (1.0.0 on the user's PC), fixed in 1.0.1:**
1. **Sample fill colour…** crashed: the dialog did not offer the clicked point. There is now a
   test that clicks the bar in the real dialog.
2. **The Range value flipped between two numbers.** Windows OCR read the leading "2" of
   `288M / 750M` as "4" for 5–10 s at a time. Two agreeing misreads were enough to be believed,
   so the value jumped between ~290M and ~490M. Now:
   - a reading that does not fit is OCR'd again from the black-and-white image, and the version that fits is used;
   - once the rate is measured, an increase must match it (four times the rate plus 20 display steps),
     not just stay under 1.5× the last value;
   - a value that does not fit replaces the accepted one only after it has been read on its own for 20 s
     (3+ readings), or read at least 1.5× as often in the last 2 minutes (at least 6 times), so a
     real jump (a boost) is accepted about 20 s late instead of never;
   - the bar image of a reading that did not fit is saved (at most one a minute, ten a session) with what
     each OCR image version read, so **Export diagnostics…** shows what the OCR saw;
   - Statistics shows how many readings were ignored and how many the second OCR pass fixed.

## 5. Manual checklist for the real game (needs you)

Start with observation only: no click watchers.

1. Download the exe, check its SHA-256, start it, and allow SmartScreen (More info → Run anyway).
2. **Dashboard → Status** shows "Roblox: not found". Start Roblox and join Snipe For Animals: it changes to "found (W×H)".
3. Sit at your practice table. **Calibration → Auto-calibrate** shows the Range you see in the game.
4. **Sample fill colour…** on the filled part of the bar. **Test detection** reports the same value.
5. **Start**. Within 30 s the Training Monitor shows your Range; after about a minute, Range per minute appears.
6. Press **Ctrl+Alt+P** in Roblox: the app pauses; press it again to resume. Press **Ctrl+Alt+X**: it stops.
7. Press LEAVE in the game. Within about 2–3 minutes "Training seems to have stopped" or "Range bar not visible" appears.
8. Open the shop or another menu over the bar: "Range bar not visible" appears after 60 s, and the monitor recovers when you close it.
9. Minimise Roblox: the status shows "Roblox minimized". Restore it: monitoring continues.
10. Try windowed, maximised and full screen, on each monitor. Re-calibrate if the app asks.
11. If you are kicked for being idle or disconnected, the app shows one alert and does not click.
12. Optional: add a **notify** watcher for a pop-up, then (if you choose) a **click** watcher, and check that it
    only clicks while you leave the mouse alone with Roblox in front.

If anything differs, use **Settings → Export diagnostics…** and share the zip.
A screenshot of the Range bar would let the defaults be tuned to the real game.
