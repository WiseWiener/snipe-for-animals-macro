# Building from source

## Automatic (recommended)

Every push to `main` runs `.github/workflows/windows-build.yml` on GitHub's
Windows machines:

1. **tests:** `ruff` and the full `pytest` suite on Windows with Python 3.12.
2. **build:** installs `requirements-build.txt`, then runs `scripts/build_exe.ps1` and
   `scripts/verify_exe.ps1`. The verification copies the exe *alone* into an empty
   temporary folder, removes Python from `PATH`, and clears the app's AppData folders.
   It then runs the exe's `--self-test` (libraries, bundled icon, data folders,
   profiles, simulated monitoring, emergency stop, Windows capture, global hotkeys,
   Windows OCR, measured performance) and its `--smoke-test` (opens the real window,
   visits every page, calibrates and monitors the simulator, emergency stop, both themes,
   clean shutdown). It also checks that the folders were created and that nothing was written next to the exe.
3. **Artifacts:**
   - `Snipe for Animals Macro.exe` and `SHA256.txt`
   - the verification reports and `pip-freeze.txt`
   - `Snipe-for-Animals-Macro-Source.zip`
4. **release:** pushing a tag such as `v1.0.0` publishes the exe, its hash and the source zip as a GitHub release.

## On your own Windows PC

Needs 64-bit Python 3.12 from python.org.

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-build.txt
powershell -ExecutionPolicy Bypass -File scripts\run_tests.ps1
powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1
powershell -ExecutionPolicy Bypass -File scripts\verify_exe.ps1
```

Output: `dist\Snipe for Animals Macro.exe` and `dist\SHA256.txt`.

To run from source: `.venv\Scripts\python -m sfa_macro` (add `--simulate` for the practice simulator).

## Regenerating assets

- Icon: `python scripts/make_icon.py` writes `packaging/icon.ico`, `packaging/icon.png` and `sfa_macro/gui/icon.png`.
- Version metadata: written by `scripts/write_version_info.py` from `sfa_macro/__init__.py` at build time.

## Tests on Linux or macOS

The vision, engine, profile and GUI tests run anywhere. The Windows backend is tested
through a fake Win32 layer:

```bash
QT_QPA_PLATFORM=offscreen python -m pytest -q
```
