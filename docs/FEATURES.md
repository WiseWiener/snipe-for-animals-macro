# Verified features and known limitations

"Verified" says *how* something was checked:

- **Windows CI:** on a real Windows Server 2025 machine (GitHub Actions), from the built exe
- **Windows tests:** the automated suite, run on that Windows machine
- **Simulator:** against the built-in model of the game (not the real game)
- **Not verified:** needs the real game or a real desktop PC

## Features

| Feature | Verified |
|---|---|
| Single `Snipe for Animals Macro.exe`, runs alone from an empty folder without Python, no console window, custom icon and version metadata | Windows CI |
| Creates its AppData folders on first launch; writes nothing next to the exe | Windows CI |
| GUI opens; all 7 pages render; both themes; clean shutdown | Windows CI (smoke test from the exe) |
| Screen capture (GDI) of a screen area | Windows CI |
| Global hotkeys register (RegisterHotKey) | Windows CI |
| Windows text recognition reads `SAVANNA 351 / 750` from a rendered image | Windows CI |
| Emergency stop stops the engine (well under 0.1 s) | Windows CI (from the exe) and simulator |
| Range parsing (suffixes K…Dc, separators, decimal commas, OCR confusions, area names) | Windows tests |
| Auto-calibration of the Range bar by OCR; manual selection; fill-colour sampling | Simulator |
| Range/min within 10% of the true rate; time to gate; gained Range | Simulator |
| Alerts: gate reached / new area, target Range (once), stalled training, bar hidden, disconnect / idle kick (once, never clicks) | Simulator |
| Bar-fill fallback, including taking over when OCR stops and noticing a new area without OCR | Simulator |
| Garbled or failed OCR never produces a reading that goes backwards or runs ahead of the game | Simulator (30% garbled + 10% failed reads) |
| Minimised Roblox → waits (simulator and fake Win32); closed Roblox → stops after the grace period (simulator) | Simulator |
| Custom watchers: notify / sound / pause / click; hourly cap; cooldown; confirm-after-click | Simulator and fake Win32 |
| No click while Roblox is not in front, while the user moves the mouse, or where another window covers the target | Simulator and fake Win32 |
| Every input inside the Roblox window; rate-limited; held input released on stop | Windows tests (fake Win32) |
| Profiles: create, rename, duplicate, delete, import (hardened), export, restore defaults | Windows tests |
| Diagnostics export (logs, diagnostic images, profile only) | Windows tests |
| Practice simulator with its own profiles | Simulator |
| CPU and memory use | Windows CI measures it on every build (see TESTING.md) |

## Known limitations

1. **Only briefly run against the real game.** Version 1.0.0 found Roblox, calibrated and read the real Range
   bar (`265M / 750M`) on one 1440p PC, but Windows OCR sometimes misread its first digit (288M as 488M).
   1.0.1 holds such readings back; it does not make OCR itself read the game's font better. The real bar
   has not been seen by the developer: a screenshot, or the images 1.0.1 saves for diagnostics, would let
   the image preparation be tuned. Everything else game-facing was checked only against the simulator.
   A real jump in Range (e.g. a boost) is shown about 20 s late, because it first has to rule out a misread.
2. **Disconnect detection relies on keywords** ("disconnected", "lost connection",
   "reconnect", "you were kicked", "error code", "idle"). Non-English Roblox
   needs your own keywords (Features → Disconnect Watch), or a captured image of the message.
3. **Text recognition needs a Windows OCR language** (normally present with English
   Windows). Without it, only the bar-fill reader works: percentages, not exact numbers.
4. **The bar-fill reader** needs a sampled fill colour, plus a tight manual selection or a
   period of successful OCR readings. It cannot know the next gate's value after an area change.
5. **Not tested on a physical desktop:** multiple monitors at mixed scaling, 4K, and
   high-refresh displays have been tested only through the coordinate code and the fake Win32 layer.
   Real full-screen Roblox capture has not been tested.
6. **The exe is unsigned**, so SmartScreen warns on first launch. It is about 97 MB
   (Qt, OpenCV and NumPy are bundled) and unpacks to a temporary folder at each start, which takes a few seconds.
7. **Sniping, buying, codes and gamepasses are intentionally not automated** (docs/RESEARCH.md §6).
8. Mechanics that no reliable source confirms (rebirth, offline earnings, events) are not modelled.
