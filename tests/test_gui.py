"""GUI tests: the real main window, offscreen, driving the simulator in real time."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402

from sfa_macro.config import AppSettings, Profile, ProfileStore  # noqa: E402
from sfa_macro.core.events import EventBus  # noqa: E402
from sfa_macro.platform import create_platform  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield app


def pump(sec):
    loop = QEventLoop()
    QTimer.singleShot(int(sec * 1000), loop.quit)
    loop.exec()


@pytest.fixture
def window(qapp, isolated_home):
    from sfa_macro.app import setup_logging
    from sfa_macro.gui.main_window import MainWindow
    bus = EventBus()
    store = ProfileStore()
    store.save(Profile(name="Default"))
    setup_logging(bus)
    plat = create_platform(simulate=True)
    w = MainWindow(plat, store, AppSettings(), bus, qapp)
    w.resize(1200, 820)
    w.show()
    pump(0.2)
    yield w
    w.close()


def wait_for(cond, timeout=10.0):
    import time
    end = time.time() + timeout
    while time.time() < end:
        pump(0.05)
        if cond():
            return True
    return cond()


def test_all_pages_build_and_switch(window):
    from sfa_macro.gui.main_window import PAGES
    for i, title in enumerate(PAGES):
        window.go_to(title)
        pump(0.02)
        assert window.pages.currentIndex() == i
    assert window.profile.general.theme == "dark"            # dark by default


def test_calibrate_start_and_emergency_stop(window):
    window.auto_calibrate_range()
    assert wait_for(lambda: not window._busy and window.profile.range.region is not None)
    window.start_macro()
    assert wait_for(lambda: window.engine.stats.get("readings_ok") >= 2, 15)
    pump(1.2)
    assert window.range_big.text().replace(" ", "").endswith("/750")
    assert window.engine.platform.input_log == []                      # monitoring sends no input
    window.emergency_stop()
    assert wait_for(lambda: not window.engine.is_alive(), 3)
    window._refresh_slow()
    assert "Emergency stopped" in window.dash_status.text()


def test_theme_switch(window):
    window.profile.general.theme = "light"
    window._on_profile_changed("general.theme")
    light = window.colors.bg
    window.profile.general.theme = "dark"
    window._on_profile_changed("general.theme")
    assert window.colors.bg != light


def test_profile_actions(window, monkeypatch, tmp_path):
    from sfa_macro.gui import main_window as mw
    names = iter(["Alt", "Alt copy", "Alt renamed"])
    monkeypatch.setattr(mw.QInputDialog, "getText", lambda *a, **k: (next(names), True))
    monkeypatch.setattr(mw.QMessageBox, "question", lambda *a, **k: mw.QMessageBox.Yes)
    window.new_profile()
    assert window.profile.name == "Alt"
    window.duplicate_profile()
    assert set(window.store.list()) == {"Default", "Alt", "Alt copy"}
    window.rename_profile()
    assert window.profile.name == "Alt renamed" and "Alt" not in window.store.list()
    window.profile.range.stall_after_s = 333
    window.restore_defaults()
    assert window.profile.range.stall_after_s == mw.Profile().range.stall_after_s
    # Export, then a refused import shows why.
    out = tmp_path / "exp.zip"
    monkeypatch.setattr(mw.QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    window.export_profile()
    assert out.exists()
    bad = tmp_path / "bad.zip"
    import zipfile
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("profile.json", "{}")
        z.writestr("../evil.txt", "x")
    shown = []
    monkeypatch.setattr(mw.QFileDialog, "getOpenFileName", lambda *a, **k: (str(bad), ""))
    monkeypatch.setattr(mw.QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))
    window.import_profile()
    assert shown and "unsafe" in shown[0]
    assert not (tmp_path / "evil.txt").exists()


def test_identical_hotkeys_keep_emergency_stop(window):
    window.profile.safety.pause_hotkey = window.profile.safety.emergency_hotkey
    window._install_hotkeys()
    assert list(window.hotkeys.bindings.values()) == [window.engine.emergency_stop]
    assert "same as the emergency stop" in window.banner.text.text()


def test_hotkey_press_triggers_emergency_stop(window):
    window.auto_calibrate_range()
    assert wait_for(lambda: not window._busy)
    window.start_macro()
    assert wait_for(lambda: window.engine.is_alive())
    window.hotkeys.press(window.profile.safety.emergency_hotkey)
    assert wait_for(lambda: not window.engine.is_alive(), 3)
    assert window.engine.last_reason == "EMERGENCY STOP"


def test_hotkey_text():
    from sfa_macro.gui.main_window import pretty_hotkey, qt_hotkey
    assert pretty_hotkey("ctrl+alt+x") == "Ctrl+Alt+X"
    assert qt_hotkey("ctrl+alt+x").toString() == "Ctrl+Alt+X"
    assert qt_hotkey("nonsense") is None


def test_diagnostics_zip_holds_only_local_logs(window, tmp_path):
    import zipfile

    from sfa_macro import paths
    from sfa_macro.gui.main_window import export_diagnostics_zip
    (paths.diagnostics_dir() / "x.png").write_bytes(b"png")
    (paths.diagnostics_dir() / "secret.txt").write_text("no")
    window._save_profile()
    out = export_diagnostics_zip(tmp_path / "diag", window.store.profile_dir("Default") / "profile.json")
    names = zipfile.ZipFile(out).namelist()
    assert out.suffix == ".zip" and "profile.json" in names and "diagnostics/x.png" in names
    assert "diagnostics/secret.txt" not in names
    assert all(n.startswith(("logs/", "diagnostics/")) or n in ("profile.json", "about.txt") for n in names)


def test_double_click_current_profile_does_not_create_one(window):
    lst = window.profile_list
    window._refresh_profiles_list()
    item = lst.item(0)
    assert "(current)" in item.text()
    lst.itemDoubleClicked.emit(item)
    pump(0.05)
    assert window.profile.name == "Default"
    assert window.store.list() == ["Default"]


def test_rename_current_profile_does_not_resurrect_old(window, monkeypatch):
    from sfa_macro.gui import main_window as mw
    monkeypatch.setattr(mw.QInputDialog, "getText", lambda *a, **k: ("Renamed", True))
    window.rename_profile()
    assert window.store.list() == ["Renamed"]
    assert window.profile.name == "Renamed"


def test_profile_cannot_change_while_a_step_runs(window):
    window.store.save(Profile(name="Second"))
    window._busy = True
    window.switch_profile("Second")
    assert window.profile.name == "Default"
    window._busy = False


def test_select_dialogs_are_freed_after_closing(window):
    import numpy as np
    from sfa_macro.gui.widgets import SelectDialog
    for _ in range(3):
        dlg = SelectDialog(np.zeros((900, 1440, 3), np.uint8), "t", "t", parent=window)
        dlg.done(0)
    del dlg
    pump(0.1)
    assert window.findChildren(SelectDialog) == []


def test_sample_fill_colour_by_clicking_the_bar(window, monkeypatch):
    """Regression: the real 1.0.0 build crashed here ('SelectDialog' had no picked_pixel)."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from sfa_macro.gui import widgets

    def fake_exec(dlg):
        dlg.show()
        pump(0.05)
        c = dlg.canvas
        QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, QPoint(c.width() // 2, c.height() // 2))
        return 1
    monkeypatch.setattr(widgets.SelectDialog, "exec", fake_exec)
    window.profile.range.fill_color = None
    window.sample_fill_color()
    assert wait_for(lambda: not window._busy and window.profile.range.fill_color is not None)
    assert len(window.profile.range.fill_color) == 3
    assert "Fill colour sampled" in window.banner.text.text()


def test_switching_profile_refreshes_log_colours_and_level(window):
    import logging
    p = Profile(name="Dark")
    p.general.theme = "dark"
    p.general.log_level = "DEBUG"
    window.store.save(p)
    window.switch_profile("Dark")
    assert window.logview.colors is window.colors
    assert logging.getLogger("sfa_macro").level == logging.DEBUG


def test_game_window_names_field_edits_list(qapp, tmp_path):
    from PySide6.QtWidgets import QLineEdit

    from sfa_macro.config import Profile
    from sfa_macro.gui.binding import Binder
    prof = Profile(name="x")
    changed = []
    b = Binder(lambda: prof, changed.append)
    w = QLineEdit()
    w.setProperty("bindList", True)
    b.bind(w, "general.game_owner_names")
    b.load()
    assert w.text() == "Roblox, RobloxPlayer"
    w.setText(" Roblox ,MyLauncher,, ")
    w.editingFinished.emit()
    assert prof.general.game_owner_names == ["Roblox", "MyLauncher"]
    w.setText("  ")                      # empty: restore instead of saving an empty list
    w.editingFinished.emit()
    assert prof.general.game_owner_names == ["Roblox", "MyLauncher"]
    assert w.text() == "Roblox, MyLauncher"


@pytest.mark.parametrize("key", ["equal", "minus", "delete", "esc", "f5", "space", "x"])
def test_qt_hotkeys_are_never_empty(qapp, key):
    from sfa_macro.gui.main_window import qt_hotkey
    seq = qt_hotkey(f"ctrl+alt+{key}")
    assert seq is not None and not seq.isEmpty() and not seq.toString().endswith("+")


def test_main_window_on_windows_backend(qapp, isolated_home):
    """The whole window on the Windows backend (fake Win32 layer over the simulator)."""
    import sys
    sys.path.insert(0, os.path.dirname(__file__))
    from test_windows_engine import SimWinApi

    from sfa_macro.app import setup_logging
    from sfa_macro.clock import RealClock
    from sfa_macro.gui import main_window as mw
    from sfa_macro.platform.sim import SimGame, SimOptions
    from sfa_macro.platform.windows import WinPlatform
    bus = EventBus()
    store = ProfileStore()
    store.save(Profile(name="Default"))
    setup_logging(bus)
    game = SimGame(RealClock(), SimOptions())
    plat = WinPlatform(api=SimWinApi(game), ocr=None, clock=game.clock)
    plat.hotkey_listener = lambda: _NoHotkeys()
    w = mw.MainWindow(plat, store, AppSettings(), bus, qapp)
    try:
        w.show()
        pump(0.2)
        w._refresh_slow()
        html = w.dash_status.text()
        assert "found (1280×720" in html and "not available" in html          # no OCR in this fake
        assert "window only" in w.estop_label.text()                          # hotkeys failed: says so
        plat.notify("t", "m")                                                 # no tray offscreen: no error
    finally:
        w.close()


class _NoHotkeys:
    active = False

    def start(self, bindings):
        return False

    def stop(self):
        pass
