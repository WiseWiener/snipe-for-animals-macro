# User guide

## 1. Starting the app

Double-click **`Snipe for Animals Macro.exe`**. The first time, Windows SmartScreen
may warn that the app is unrecognised, because it is not code-signed: click
**More info → Run anyway**. Only one copy runs at a time.

Do **not** run Roblox or this app "as administrator". If Roblox is elevated and
this app is not, Windows silently blocks clicks to it; the app detects that and
tells you.

## 2. Calibration (once, and again after changing the window size)

Open **Calibration**.

1. **Find Roblox window.** Shows the window it found and its size. Windowed,
   maximised and full screen all work, on any monitor and at any Windows scaling.
2. Sit at your practice table so the Range bar is on screen, then click **Auto-calibrate**.
   Windows' built-in text recognition finds the numbers (e.g. `351 / 750`) near the
   top of the window and saves that area. The card then shows what it read.
3. *(Optional, recommended)* **Sample fill colour…**: click on the coloured
   (filled) part of the bar. This enables the backup reader, which keeps working
   for moments when the text cannot be read.
4. **Test detection**: runs every recogniser once and reports what it sees. It never clicks.

If automatic calibration fails (for example, no text-recognition language is installed),
use **Select the bar manually…** and drag a box **tightly around the bar itself**,
then **Sample fill colour…**. The app then reads the bar's fill: you get the
percentage, rate and time to the gate, but not the exact numbers.

The calibration is stored as fractions of the window, so moving the window is
fine. If the window's shape changes a lot, the app tells you to calibrate again.
**Reset** clears it.

## 3. Monitoring

Press **Start** (top right). The Dashboard shows:

- **Training Monitor:** your Range / next gate, a progress bar, and when it last changed.
- **Gained, Range per minute, Time to next gate:** measured from the readings, never invented.
  They show "measuring…" until there is enough data (at least two changes over 20 seconds).
- **Read confidence:** the share of recent attempts that produced a valid reading.
- **Status:** Roblox found or not, game state, active features, calibration,
  text recognition, emergency-stop scope.

Alerts (Windows notification and/or a sound, under Settings) are sent when:

| Alert | When |
|---|---|
| Range gate reached / New area unlocked | The bar reaches its gate, or moves on to the next area |
| Target Range reached | Your own target (Features → Training Monitor) is reached |
| Training seems to have stopped | Range has not changed for at least *Alert if Range is flat for at least* (default 90 s), and much longer than the normal gap between increases |
| Range bar not visible | No valid reading for *Bar not visible after* (default 60 s). You left the table, a menu covers the bar, or the UI changed |
| Disconnected / kicked for being idle | Roblox's message is on screen |

Monitoring works while Roblox is in the background or another window covers it.
When Roblox is minimised, the app waits; when Roblox closes, it stops after
*Stop if Roblox is gone for*.

## 4. Custom watchers (Features page)

**Add rule…** asks you to drag a box around something on your game screen (for
example a pop-up). When that image appears again, the rule can:

- **notify** (default) or **sound**: an alert;
- **pause**: pause the app;
- **click**: click its centre. You must confirm this when choosing it.

Every rule has a **Confidence** threshold (how closely the screen must match),
a **Cooldown**, a **Max / hour** cap, and either searches near where it was captured
or the whole window. **Test selected** shows whether, and how confidently, it is found now.
The **Preview** shows the captured image.

Clicks are sent only when **all** of the following are true:

- the rule's action is "click";
- Roblox is the active window;
- the target is inside the Roblox window and not covered by another window;
- you have not moved the mouse for *Mouse must be still for* (default 5 s);
- the click rate is under *Maximum clicks per second* (default 2).

After clicking, the app checks that the image went away. If clicks keep failing,
it pauses.

## 5. Keyboard shortcuts

| Shortcut | Action |
|---|---|
| **Ctrl+Alt+X** | Emergency stop: stops everything and releases any held mouse button or key |
| **Ctrl+Alt+P** | Pause / resume |

Change them under **Settings → Keyboard shortcuts** (for example `ctrl+shift+f8`).
They are global: they work from any program. If another program already uses
them, the Dashboard says "this window only"; choose different keys. Bare F12 is
reserved by Windows.

## 6. Profiles

**Profiles** page: **Load**, **New**, **Duplicate**, **Rename**, **Delete**,
**Import…**, **Export…** and **Restore defaults**. A profile holds every
setting, the calibration and the watcher images. Imported profiles are checked:
only `profile.json` and PNG images are accepted, with size limits, and nothing can be written outside the profile's
folder.

## 7. Practice simulator

**Settings → Open practice simulator** opens a second window running on a
built-in model of the game, with its own profiles. Its **Simulator controls**
(Dashboard) can stop training, show a pop-up, disconnect, minimise or close the
fake Roblox, so you can see every alert. It never touches the real game.

## 8. Troubleshooting

| Problem | What to do |
|---|---|
| "Roblox window not found" | Start Roblox and join the game. If you use a different launcher, add its process name under Settings → Game window names |
| Auto-calibrate cannot find the bar | Sit at the practice table so the bar shows; make the window bigger; or use **Select the bar manually…** and **Sample fill colour…** |
| "Text recognition: not available" | Windows needs an OCR language: Settings → Time & language → Language → add English (or your language). Until then the bar-fill reader is used |
| Readings fail or "Range bar not visible" | Run **Test detection**. Re-calibrate after changing the window size or Roblox's UI scale |
| Shortcuts say "this window only" | Another program uses them: choose different ones |
| Clicks do nothing | Roblox may be running as administrator; restart it normally |
| SmartScreen blocks the exe | More info → Run anyway (the exe is unsigned). Antivirus tools may scan a new exe once; that is normal |
| Something else | **Settings → Export diagnostics…** saves the logs, recent diagnostic screenshots and the profile into one zip, on your PC only |

Logs: `%LOCALAPPDATA%\Snipe for Animals Macro\Logs\sfa-macro.log` (rotated at 2 MB, 5 kept).
