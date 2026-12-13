"""``--smoke-test``: drive the real window in simulation mode and report.

Used by the release build to prove that the packaged executable's GUI opens,
its pages render, calibration and monitoring work, the emergency-stop hotkey
path stops the engine, both themes apply, and the app shuts down cleanly.
"""
from __future__ import annotations

import json
import time
import traceback
from pathlib import Path

from PySide6.QtCore import QTimer

from .. import APP_NAME, __version__
from .main_window import PAGES


def run_smoke_test(win, app, report_path: str) -> None:
    steps: list[dict] = []
    started = time.time()

    def record(name: str, ok: bool, detail: str = "") -> None:
        steps.append({"name": name, "ok": bool(ok), "detail": detail, "t": round(time.time() - started, 2)})

    def wait_until(cond, timeout: float):
        end = time.time() + timeout
        while time.time() < end:
            app.processEvents()
            if cond():
                return True
            time.sleep(0.02)
        return cond()

    def finish() -> None:
        report = {"app": APP_NAME, "version": __version__, "passed": all(s["ok"] for s in steps) and bool(steps),
                  "steps": steps}
        Path(report_path).write_text(json.dumps(report, indent=2), "utf-8")
        app.exit(0 if report["passed"] else 1)

    def run() -> None:
        try:
            record("window shown", win.isVisible(), f"{win.width()}x{win.height()}")
            record("icon loaded", not app.windowIcon().isNull())
            for title in PAGES:
                win.go_to(title)
                app.processEvents()
                record(f"page {title}", win.pages.currentIndex() == PAGES.index(title))
            win.go_to("Calibration")
            win.auto_calibrate_range()
            ok = wait_until(lambda: not win._busy, 20) and win.profile.range.region is not None
            record("auto-calibration", ok, str(win.profile.range.region))
            win.go_to("Dashboard")
            win.start_macro()
            ok = wait_until(lambda: win.engine.stats.get("readings_ok") >= 2, 20)
            record("monitoring reads the Range bar", ok,
                   f"{int(win.engine.stats.get('readings_ok'))} readings; "
                   f"{win.engine.stats.snapshot()['info'].get('range', {}).get('text')}")
            spec = win.profile.safety.emergency_hotkey
            press = getattr(win.hotkeys, "press", None)
            t0 = time.time()
            if press is not None:
                press(spec)            # the same callback Windows' hotkey would call
            else:
                win.emergency_stop()
            ok = wait_until(lambda: not win.engine.is_alive(), 5)
            record("emergency stop", ok and win.engine.last_reason == "EMERGENCY STOP",
                   f"stopped in {time.time() - t0:.2f} s")
            for theme in ("light", "dark"):
                win.profile.general.theme = theme
                win._on_profile_changed("general.theme")
                app.processEvents()
                record(f"theme {theme}", win.colors is not None)
            win.go_to("Statistics")
            app.processEvents()
            record("statistics table", win.stats_table.rowCount() > 10, f"{win.stats_table.rowCount()} rows")
            win.close()
            app.processEvents()
            record("clean shutdown", not win.engine.is_alive())
        except Exception as e:  # noqa: BLE001
            record("unexpected error", False, f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=5)}")
        finish()

    QTimer.singleShot(500, run)
