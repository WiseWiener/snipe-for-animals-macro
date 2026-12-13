"""GUI tests: the real main window, offscreen, driving the simulator in real time."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402

from sfa_macro import calibration as cal  # noqa: E402
from sfa_macro.config import AppSettings, Profile, ProfileStore  # noqa: E402
from sfa_macro.core.events import EventBus  # noqa: E402
from sfa_macro.core.state import EngineStatus  # noqa: E402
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


def test_all_pages_build_and_switch(window):
    for i in range(window.nav.count()):
        window.nav.setCurrentRow(i)
        pump(0.05)
        assert window.pages.currentIndex() == i
    assert window.start_btn.isEnabled() and not window.stop_btn.isEnabled()


def test_start_pause_resume_stop_and_stats(window):
    mc = cal.auto_calibrate_meter(window.platform, window.clock, window.profile, window.library)
    window._apply_meter_calibration(mc)
    window.start_macro()
    pump(9)
    game = window.platform.game
    assert len(game.throws) >= 1
    assert window.stat["throws"].value.text() not in ("—", "0")
    assert "Throw #1" in window.logview.toPlainText()
    window.toggle_pause()
    pump(0.4)
    assert window.engine.status == EngineStatus.PAUSED and window.pause_btn.text() == "Resume"
    window.toggle_pause()
    pump(0.4)
    assert window.engine.status in (EngineStatus.RUNNING, EngineStatus.WAITING)
    window.engine.emergency_stop()
    pump(0.8)
    assert not window.engine.is_alive()
    assert window.start_btn.isEnabled()


def test_widget_edits_update_and_persist_profile(window):
    from PySide6.QtWidgets import QDoubleSpinBox
    spins = [w for w, p in window.binder.items if p == "throw.min_interval_s"]
    assert spins and isinstance(spins[0], QDoubleSpinBox)
    spins[0].setValue(2.5)
    assert window.profile.throw.min_interval_s == 2.5
    pump(0.6)                                   # debounced save
    assert window.store.load("Default").throw.min_interval_s == 2.5
    window.activity_radios["train"].setChecked(True)
    assert window.profile.general.activity == "train"


def test_theme_switch(window):
    from PySide6.QtWidgets import QComboBox
    combo = [w for w, p in window.binder.items if p == "general.theme"][0]
    assert isinstance(combo, QComboBox)
    combo.setCurrentIndex(combo.findData("dark"))
    assert window.colors.bg == "#16181d"
    combo.setCurrentIndex(combo.findData("light"))
    assert window.colors.bg == "#f4f5f7"


def test_profile_switch_keeps_separate_settings(window):
    window.store.save(Profile(name="Second"))
    window.profile.throw.min_interval_s = 7.0
    window._save_profile()
    window.switch_profile("Second")
    assert window.profile.name == "Second"
    assert window.profile.throw.min_interval_s == Profile().throw.min_interval_s
    window.switch_profile("Default")
    assert window.profile.throw.min_interval_s == 7.0


def test_hotkey_conversion(monkeypatch):
    from sfa_macro.gui import main_window as mw
    from sfa_macro.gui.main_window import pretty_hotkey, qt_hotkey
    monkeypatch.setattr(mw, "IS_MAC", True)
    assert pretty_hotkey("ctrl+option+x") == "⌃⌥X"
    monkeypatch.setattr(mw, "IS_MAC", False)
    assert pretty_hotkey("ctrl+option+x") == "Ctrl+Alt+X"
    seq = qt_hotkey("ctrl+option+x").toString()
    assert seq in ("Meta+Alt+X", "Ctrl+Alt+X")
    assert qt_hotkey("nonsense") is None


# ------------------------------------------------------------- audit regressions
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


def test_identical_hotkeys_keep_emergency_stop(window):
    window.profile.safety.pause_hotkey = window.profile.safety.emergency_hotkey
    window._install_hotkeys()
    assert list(window.hotkeys.bindings.values()) == [window.engine.emergency_stop]
    assert "same as the emergency-stop" in window.banner.text.text()


def test_switching_profile_refreshes_log_colours_and_level(window):
    import logging
    p = Profile(name="Dark")
    p.general.theme = "dark"
    p.general.log_level = "DEBUG"
    window.store.save(p)
    window.switch_profile("Dark")
    assert window.logview.colors is window.colors
    assert logging.getLogger("sfa_macro").level == logging.DEBUG


@pytest.mark.parametrize("key", ["equal", "minus", "delete", "esc", "f5", "space", "x"])
def test_qt_hotkeys_are_never_empty(qapp, key):
    from sfa_macro.gui.main_window import qt_hotkey
    seq = qt_hotkey(f"ctrl+option+{key}")
    assert seq is not None and not seq.isEmpty() and not seq.toString().endswith("+")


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


def test_main_window_in_windows_mode(qapp, isolated_home, monkeypatch):
    """The whole window on the Windows backend (fake Win32 layer over the simulator)."""
    import sys
    sys.path.insert(0, os.path.dirname(__file__))
    from test_windows_engine import SimWinApi

    from sfa_macro.app import setup_logging
    from sfa_macro.clock import RealClock
    from sfa_macro.gui import main_window as mw
    from sfa_macro.platform.sim import SimGame, SimOptions
    from sfa_macro.platform.windows import WinPlatform
    monkeypatch.setattr(mw, "IS_WIN", True)
    monkeypatch.setattr(mw, "IS_MAC", False)
    assert mw.pretty_hotkey("ctrl+option+x") == "Ctrl+Alt+X"
    assert mw.pretty_hotkey("cmd+shift+f8") == "Shift+Win+F8"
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
        w._refresh_permissions()
        labels = " ".join(lbl.text() for lbl, *_ in w.perm_labels.values())
        assert "Input to Roblox" in labels and "OK" in labels and "Not granted" not in labels
        texts = [b.text() for b in w.findChildren(QtWidgets.QPushButton)]
        assert "Open System Settings" not in texts and "Request access" not in texts
        assert "Safety → Hotkeys" in w.hotkey_status.text()          # fallback message (no global hotkeys)
        w._refresh_slow()
        assert "Roblox window found" in w.ready_label.text()
        assert "Input allowed" in w.ready_label.text()
        plat.notify("t", "m")                                        # no tray offscreen: must not fail
    finally:
        w.close()
    assert plat._notify_handler is None or w._tray is None


class _NoHotkeys:
    active = False

    def start(self, bindings):
        return False

    def stop(self):
        pass
