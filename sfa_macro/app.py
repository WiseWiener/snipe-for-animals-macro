"""Application entry point.

Besides starting the GUI, the executable has two verification modes used by
the release build (and useful for troubleshooting):

* ``--self-test REPORT.json`` – headless checks of the bundled libraries and
  resources, the AppData folders, Windows capture / hotkeys / OCR, the
  simulator and the emergency stop. Exit code 0 when every required check passed.
* ``--smoke-test REPORT.json`` – opens the real window in simulation mode,
  visits every page, starts monitoring, triggers the emergency stop and quits.
"""
from __future__ import annotations

import argparse
import faulthandler
import json
import logging
import logging.handlers
import os
import platform as _pyplatform
import sys
import time
import traceback
from pathlib import Path

from . import APP_NAME, __version__, paths
from .core.events import EventBus


class BusLogHandler(logging.Handler):
    """Forwards log records to the GUI's event bus (thread-safe, never blocks)."""

    def __init__(self, bus: EventBus):
        super().__init__()
        self.bus = bus
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def emit(self, record):
        try:
            self.bus.emit("log", (record.levelname, self.format(record)))
        except Exception:  # noqa: BLE001
            self.handleError(record)


LOG_FILE = "sfa-macro.log"


def setup_logging(bus: EventBus | None, level: str = "INFO") -> None:
    root = logging.getLogger("sfa_macro")
    root.setLevel(level)
    root.propagate = False
    for h in list(root.handlers):
        root.removeHandler(h)
    # Bounded: 5 × 2 MB at most.
    fh = logging.handlers.RotatingFileHandler(paths.logs_dir() / LOG_FILE, maxBytes=2_000_000,
                                              backupCount=4, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    root.addHandler(fh)
    if bus is not None:
        root.addHandler(BusLogHandler(bus))
    if sys.stderr is not None and os.environ.get("SFA_MACRO_STDERR_LOG"):
        sh = logging.StreamHandler()
        sh.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        root.addHandler(sh)


def parse_args(argv=None):
    ap = argparse.ArgumentParser(prog="snipe-for-animals-macro", description=f"{APP_NAME} {__version__}")
    ap.add_argument("--simulate", action="store_true",
                    help="run against the built-in game simulator (no real input is sent)")
    ap.add_argument("--profile", help="profile to load at start")
    ap.add_argument("--self-test", metavar="REPORT", help="run headless checks, write a JSON report and exit")
    ap.add_argument("--smoke-test", metavar="REPORT", help="open the window in simulation mode, exercise it, exit")
    ap.add_argument("--version", action="version", version=__version__)
    return ap.parse_args(argv)


def resource_path(*parts: str) -> Path:
    """A file bundled with the app (inside the one-file .exe, or the source tree)."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base.joinpath("sfa_macro", *parts)


# --------------------------------------------------------------------------- #
# Self-test
# --------------------------------------------------------------------------- #
def run_self_test(report_path: str) -> int:
    checks: list[dict] = []

    def check(name: str, required: bool = True):
        def deco(fn):
            t0 = time.perf_counter()
            try:
                detail = fn()
                checks.append({"name": name, "ok": True, "required": required, "detail": detail,
                               "ms": round((time.perf_counter() - t0) * 1000, 1)})
            except Exception as e:  # noqa: BLE001
                checks.append({"name": name, "ok": False, "required": required, "detail": f"{type(e).__name__}: {e}",
                               "trace": traceback.format_exc(limit=4)})
            return fn
        return deco

    @check("libraries")
    def _libs():
        import cv2
        import numpy
        import psutil
        import PySide6
        from PySide6 import QtCore, QtGui, QtWidgets  # noqa: F401
        return {"numpy": numpy.__version__, "opencv": cv2.__version__, "pyside6": PySide6.__version__,
                "psutil": psutil.__version__}

    @check("bundled resources")
    def _res():
        import cv2
        icon = resource_path("gui", "icon.png")
        img = cv2.imread(str(icon), cv2.IMREAD_UNCHANGED)
        if img is None:
            raise RuntimeError(f"icon not loadable at {icon}")
        return {"icon": str(icon), "size": list(img.shape[:2])}

    @check("data folders")
    def _dirs():
        out = {}
        for name, d in (("app data", paths.app_support_dir()), ("profiles", paths.profiles_dir()),
                        ("logs", paths.logs_dir()), ("diagnostics", paths.diagnostics_dir())):
            probe = d / ".write-test"
            probe.write_text("ok", "utf-8")
            probe.unlink()
            out[name] = str(d)
        return out

    @check("profiles")
    def _profiles():
        from .config import Profile, ProfileStore
        store = ProfileStore()
        if not store.exists("Default"):
            store.save(Profile(name="Default"))
        p = store.load("Default")
        return {"profiles": store.list(), "loaded": p.name}

    @check("simulated monitoring")
    def _sim():
        from .clock import VirtualClock
        from .config import Profile
        from .core.engine import MacroEngine
        from .platform.sim import SimGame, SimOptions, SimPlatform
        from . import calibration as cal
        import tempfile
        clock = VirtualClock()
        plat = SimPlatform(SimGame(clock, SimOptions()))
        prof = Profile()
        cal.apply_range_calibration(prof, cal.auto_calibrate_range(plat, prof))
        eng = MacroEngine(plat, prof, Path(tempfile.mkdtemp()), clock=clock)
        eng.start()
        end = time.time() + 20
        while time.time() < end and eng.stats.get("readings_ok") < 5:
            time.sleep(0.01)
        eng.stop()
        ok = eng.stats.get("readings_ok")
        if ok < 5:
            raise RuntimeError(f"only {ok} Range readings")
        return {"readings_ok": int(ok), "range": eng.stats.snapshot()["info"].get("range", {}).get("text")}

    @check("emergency stop")
    def _estop():
        from .config import Profile
        from .core.engine import MacroEngine
        from .platform.sim import SimGame, SimOptions, SimPlatform
        from .clock import RealClock
        import tempfile
        clock = RealClock()
        plat = SimPlatform(SimGame(clock, SimOptions()))
        eng = MacroEngine(plat, Profile(), Path(tempfile.mkdtemp()), clock=clock)
        eng.start()
        time.sleep(0.5)
        t0 = time.perf_counter()
        eng.emergency_stop()
        eng._thread.join(2.0)
        dt = time.perf_counter() - t0
        if eng.is_alive():
            raise RuntimeError("engine still running 2 s after the emergency stop")
        return {"stopped_in_ms": round(dt * 1000, 1)}

    if sys.platform == "win32":
        @check("windows backend")
        def _win():
            from .platform.windows import WinPlatform
            plat = WinPlatform()
            api = plat.api
            vs = api.virtual_screen()
            img = api.grab_screen(vs[0], vs[1], 64, 64)
            win = plat.find_game_window(["Roblox", "RobloxPlayer"])
            out = {"virtual_screen": list(vs), "capture_shape": list(img.shape),
                   "roblox_window": None if win is None else [win.w, win.h], "ocr": plat.supports_ocr,
                   "elevated": api.self_elevated()}
            plat.close()
            return out

        @check("global hotkeys")
        def _hk():
            from .platform.windows import WinPlatform
            plat = WinPlatform()
            lst = plat.hotkey_listener()
            ok = lst.start({"ctrl+alt+shift+f9": lambda: None})
            lst.stop()
            plat.close()
            if not ok:
                raise RuntimeError("RegisterHotKey failed (another program may already use Ctrl+Alt+Shift+F9)")
            return {"registered": True}

        @check("windows text recognition", required=False)
        def _ocr():
            import cv2
            import numpy as np
            from .platform.windows import WinPlatform
            from .vision.rangebar import read_from_ocr
            plat = WinPlatform()
            if not plat.supports_ocr:
                raise RuntimeError("Windows OCR is not available (no OCR language installed?)")
            img = np.full((80, 520, 3), 255, np.uint8)
            cv2.putText(img, "SAVANNA 351 / 750", (12, 56), cv2.FONT_HERSHEY_DUPLEX, 1.3, (0, 0, 0), 2, cv2.LINE_AA)
            results = plat.ocr(img)
            reading = read_from_ocr(results)
            plat.close()
            texts = [r.text for r in results]
            if reading is None or (reading.current, reading.gate) != (351, 750):
                raise RuntimeError(f"OCR read {texts!r}")
            return {"texts": texts, "parsed": [reading.current, reading.gate, reading.area]}

    @check("performance", required=False)
    def _perf():
        """Measured costs (nothing estimated): monitoring the simulator in real
        time, and on Windows the real screen-capture and OCR calls."""
        import tempfile

        import psutil

        from . import calibration as cal
        from .clock import RealClock
        from .config import Profile
        from .core.engine import MacroEngine
        from .platform.sim import SimGame, SimOptions, SimPlatform
        out = {}
        proc = psutil.Process()
        clock = RealClock()
        plat = SimPlatform(SimGame(clock, SimOptions(width_pt=1920, height_pt=1080)))
        prof = Profile()
        cal.apply_range_calibration(prof, cal.auto_calibrate_range(plat, prof))
        eng = MacroEngine(plat, prof, Path(tempfile.mkdtemp()), clock=clock)
        eng.start()
        time.sleep(1.0)
        c0, t0 = proc.cpu_times(), time.perf_counter()
        time.sleep(8.0)
        c1, t1 = proc.cpu_times(), time.perf_counter()
        eng.stop()
        cpu = (c1.user + c1.system - c0.user - c0.system) / (t1 - t0) * 100
        out["simulated monitoring, 1080p, default settings: CPU % of one core"] = round(cpu, 1)
        out["memory (RSS) MB"] = round(proc.memory_info().rss / 2 ** 20, 1)
        out["readings in that run"] = int(eng.stats.get("readings_ok"))
        if sys.platform == "win32":
            import numpy as np

            from .platform.windows import WinPlatform
            from .vision.rangebar import prepare_for_ocr
            wp = WinPlatform()
            api = wp.api
            vx, vy, vw, vh = api.virtual_screen()

            def timed(fn, n):
                t = time.perf_counter()
                for _ in range(n):
                    fn()
                return round((time.perf_counter() - t) / n * 1000, 2)
            out["screen size"] = [vw, vh]
            out["capture 600x60 region, ms"] = timed(lambda: api.grab_screen(vx, vy, 600, 60), 30)
            out[f"capture full screen {vw}x{vh}, ms"] = timed(lambda: api.grab_screen(vx, vy, vw, vh), 5)
            if wp.supports_ocr:
                bar = np.full((60, 600, 3), (40, 40, 40), np.uint8)
                bar[:, :280] = (70, 205, 95)
                import cv2
                cv2.putText(bar, "SAVANNA 351 / 750", (150, 42), cv2.FONT_HERSHEY_DUPLEX, 0.9, (255, 255, 255), 2)
                img = prepare_for_ocr(bar)[0]
                out["Windows OCR on the bar image, ms"] = timed(lambda: wp.ocr(img), 5)
            wp.close()
        return out

    passed = all(c["ok"] for c in checks if c["required"])
    report = {"app": APP_NAME, "version": __version__, "frozen": bool(getattr(sys, "frozen", False)),
              "executable": sys.executable, "python": sys.version, "os": _pyplatform.platform(),
              "machine": _pyplatform.machine(), "passed": passed, "checks": checks}
    Path(report_path).write_text(json.dumps(report, indent=2, default=str), "utf-8")
    return 0 if passed else 1


# --------------------------------------------------------------------------- #
# GUI
# --------------------------------------------------------------------------- #
def _fatal_dialog(message: str) -> None:
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        _app = QApplication.instance() or QApplication(sys.argv[:1])
        QMessageBox.critical(None, APP_NAME, message)
    except Exception:  # noqa: BLE001
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, APP_NAME, 0x10)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.self_test:
        return run_self_test(args.self_test)
    if (args.simulate or args.smoke_test) and not os.environ.get(paths.ENV_OVERRIDE):
        # The simulator keeps its own profiles and logs, so practising never
        # overwrites the calibration of the real game.
        os.environ[paths.ENV_OVERRIDE] = str(paths.app_support_dir() / "simulator")
    try:
        faulthandler.enable(open(paths.logs_dir() / "crash.log", "a"))  # noqa: SIM115 - kept open for process life
    except OSError:
        pass
    try:
        return _run_gui(args)
    except Exception as e:  # noqa: BLE001 - last resort: show the user something useful
        logging.getLogger("sfa_macro.app").exception("startup failed")
        _fatal_dialog(f"{APP_NAME} could not start:\n\n{e}\n\nDetails were written to:\n"
                      f"{paths.logs_dir() / LOG_FILE}")
        return 1


def _run_gui(args) -> int:
    from PySide6.QtCore import QLockFile, Qt
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox

    from .config import AppSettings, Profile, ProfileStore
    from .gui.main_window import MainWindow
    from .platform import create_platform, platform_unavailable_reason

    QApplication.setApplicationName(APP_NAME)
    QApplication.setApplicationVersion(__version__)
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    if sys.platform == "win32":
        try:   # own taskbar icon/grouping instead of python.exe's
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"SnipeForAnimalsMacro.{__version__}")
        except Exception:  # noqa: BLE001
            pass
    app = QApplication(sys.argv[:1])
    app.setWindowIcon(QIcon(str(resource_path("gui", "icon.png"))))

    # One copy at a time: two would fight over the global hotkeys.
    lock = QLockFile(str(paths.app_support_dir() / "instance.lock"))   # the simulator has its own folder
    lock.setStaleLockTime(0)
    if not args.smoke_test and not lock.tryLock(100):
        QMessageBox.information(None, APP_NAME, f"{APP_NAME} is already running.")
        return 0

    bus = EventBus()
    store = ProfileStore()
    settings = AppSettings.load()
    if args.profile:
        settings.last_profile = args.profile
    if not store.list():
        store.save(Profile(name="Default"))
    level = store.load(settings.last_profile).general.log_level if store.exists(settings.last_profile) else "INFO"
    setup_logging(bus, level)
    log = logging.getLogger("sfa_macro.app")

    reason = platform_unavailable_reason()
    simulate = args.simulate or bool(args.smoke_test) or reason is not None
    platform = create_platform(simulate=simulate)
    log.info("%s %s starting on %s%s", APP_NAME, __version__, platform.name,
             f" ({reason})" if reason and not args.simulate else "")

    win = MainWindow(platform, store, settings, bus, app)
    win.show()
    if reason and not args.simulate and not args.smoke_test:
        win.banner.show_message(reason, "warning")
    if args.smoke_test:
        from .gui.smoke import run_smoke_test
        run_smoke_test(win, app, args.smoke_test)
    code = app.exec()
    lock.unlock()
    return code


if __name__ == "__main__":
    sys.exit(main())
