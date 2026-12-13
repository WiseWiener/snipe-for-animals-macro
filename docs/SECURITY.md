# Security

## What the app accesses

| Access | Used for |
|---|---|
| Pixels of the Roblox window (screen capture) | Reading the Range bar, finding watcher images and disconnect messages |
| Window list (names, positions, focus) | Finding Roblox, checking it is in front and not covered |
| Mouse position | Pausing input while you use the mouse |
| Mouse clicks / keys (`SendInput`) | **Only** for watcher rules you set to "click", and releasing held input on stop |
| Two global hotkeys (`RegisterHotKey`) | Emergency stop and pause. Only those key combinations reach the app; it does not log other keys |
| Its own folders: `%APPDATA%\Snipe for Animals Macro`, `%LOCALAPPDATA%\Snipe for Animals Macro\Logs` | Settings, profiles, logs, diagnostic screenshots |
| Files you choose in a dialog | Profile import/export, diagnostics export |

## What it does not do

- No network access at all: no analytics, telemetry, update checks or remote control.
- No access to Roblox's process memory, files or network traffic; no injection, script executors,
  client modification, anti-cheat or anti-detection features, and no anti-AFK behaviour.
- No administrator rights needed or requested.
- No obfuscation; the source is public in this repository.
- Screenshots stay on your PC unless you export them.

## Untrusted input

- **Imported profiles** (zip):
  - Only `profile.json` and `templates/*.png` are extracted.
  - At most 500 entries, 100 MB unpacked, and a 1 MB `profile.json` that must be a JSON object.
  - Every PNG is checked: its signature, a declared size of at most 8192 px (checked before decoding) and a successful decode.
  - Absolute paths, `..`, drive letters and UNC paths are refused, so a profile cannot write outside its own folder.
  - Every setting is type-checked and clamped to its range.
  - Image file names are plain names: no folders, drives, `:` streams or reserved device names.
- **Deleting** a profile only removes a folder directly inside the profiles folder.
- **Diagnostics export** includes only the app's logs, its diagnostic `.png`/`.json` files and the current profile.

## The executable

- Built by GitHub Actions from this repository's source, with pinned dependency versions
  (`requirements-build.txt`). Each run publishes `pip freeze` and the SHA-256.
- It is **not code-signed**, so SmartScreen may warn. Verify the hash:
  `Get-FileHash "Snipe for Animals Macro.exe"`.
- Antivirus programs sometimes flag one-file PyInstaller exes heuristically. Do not disable your
  antivirus; report the file to the vendor as a false positive instead, or build it yourself (docs/BUILD.md).

## Account risk

The app uses ordinary screen observation and ordinary input. It is **not**
"undetectable", and no tool can guarantee that Roblox or a game's developer
will not act against an account. Read Roblox's Terms of Use and Community
Standards (docs/RESEARCH.md §7) and decide for yourself.
