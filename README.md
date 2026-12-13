# Snipe for Animals Macro

A Windows helper for the Roblox game **Snipe For Animals** (Marde Studios). It
watches your game screen while you train. It tells you how fast your Range is
rising and when you'll reach the next area. It alerts you when an area unlocks,
when training stops, when the Range bar disappears, and when Roblox disconnects
you.

It is an **observer first**. In this game your avatar trains by itself once you
sit at the practice table (see [the research report](docs/RESEARCH.md)), so the
app never needs to click to train. It clicks only if **you** set up a Custom
Watcher with the "click" action, and only inside the Roblox window, while Roblox
is in front and you are not using the mouse.

> Unofficial fan tool, not affiliated with Roblox Corporation or Marde Studios.
> No tool can guarantee your account is safe. Read Roblox's rules before using any automation.

## Download and run

1. Download **`Snipe for Animals Macro.exe`** from the latest successful
   [Windows build](../../actions/workflows/windows-build.yml) run (artifact
   *Snipe-for-Animals-Macro-windows*; you need to be signed in to GitHub), or from
   the [Releases](../../releases) page once a release has been published.
2. Double-click it. No installer, Python or other downloads are needed.
3. Windows SmartScreen may say *"Windows protected your PC"*, because the exe is
   not code-signed. Click **More info → Run anyway**. You can check the file
   against the SHA-256 published with the release:
   `Get-FileHash "Snipe for Animals Macro.exe"` in PowerShell.

Settings are saved in `%APPDATA%\Snipe for Animals Macro` and logs in
`%LOCALAPPDATA%\Snipe for Animals Macro\Logs`. Nothing is written next to the
exe, and nothing is sent over the network.

## Quick start

1. In Roblox, sit at your practice table so the Range bar is visible at the top.
2. In the app: **Calibration → Find Roblox window → Auto-calibrate**.
3. Press **Start**. The Dashboard shows your Range, its rate per minute and the time to the next gate.
4. **Ctrl+Alt+X** is the emergency stop and **Ctrl+Alt+P** pauses or resumes, from any program.

The full guide is [docs/USER_GUIDE.md](docs/USER_GUIDE.md).

## Features

| Feature | What it does | Sends input? |
|---|---|---|
| Training Monitor | Reads the Range bar (Windows text recognition, with a bar-fill fallback); measures Range/min and the time to the next gate; alerts on new area, target Range, stalled training and hidden bar | No |
| Disconnect Watch | Recognises Roblox's disconnect / idle-kick message and alerts you once | No (never clicks Reconnect) |
| Custom watchers | Capture any part of your screen; when it appears again: notify, play a sound, pause, or click it | Only for "click" rules you create |
| Dashboard, Statistics, Logs | Live status, measured statistics, error history, live activity log | — |
| Profiles | Create, rename, duplicate, import/export (validated), restore defaults | — |
| Practice simulator | Settings → Open practice simulator: try everything without Roblox | No |

What it deliberately does **not** do: aim, shoot, catch animals, walk, buy, sell,
trade, spend Cash or Robux, redeem codes, reconnect you, or prevent idle kicks.
It never reads or changes Roblox's memory, files or network traffic.

## Documentation

- [User guide](docs/USER_GUIDE.md): calibration, features, shortcuts, troubleshooting
- [Verified features and known limitations](docs/FEATURES.md)
- [Testing and QA report](docs/TESTING.md)
- [Game research report with sources](docs/RESEARCH.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Building from source](docs/BUILD.md)
- [Security](docs/SECURITY.md)

## Licence

Provided as-is, for personal use.
