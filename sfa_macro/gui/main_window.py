"""Main application window."""
from __future__ import annotations

import logging
import os
import sys
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QProgressBar,
                               QPushButton, QScrollArea, QSpinBox, QStackedWidget, QSystemTrayIcon, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from .. import APP_NAME, __version__, calibration as cal, paths
from ..clock import RealClock
from ..config import AppSettings, Profile, ProfileStore, WatcherRule, slugify, validate_profile
from ..core.engine import MacroEngine
from ..core.events import EventBus
from ..core.state import EngineStatus
from ..platform.base import Platform, parse_hotkey
from ..vision.rangebar import format_range
from ..vision.templates import TemplateLibrary
from .binding import Binder, combo, spin
from .theme import STATUS_COLORS, Colors, apply_theme
from .widgets import Banner, Card, LogView, Pill, SelectDialog, StatCard, fmt_duration, np_to_pixmap

log = logging.getLogger(__name__)

IS_WIN = sys.platform == "win32"
PAGES = ("Dashboard", "Features", "Calibration", "Statistics", "Profiles", "Settings", "Logs")


# --------------------------------------------------------------------------- background tasks
class _TaskSignals(QObject):
    done = Signal(object)
    failed = Signal(str)


class _Task(QRunnable):
    def __init__(self, fn: Callable[[], Any]):
        super().__init__()
        self.fn = fn
        self.signals = _TaskSignals()

    def run(self):
        try:
            result = self.fn()
        except Exception as e:  # noqa: BLE001 - reported to the user
            log.debug("background task failed", exc_info=True)
            self.signals.failed.emit(str(e) or e.__class__.__name__)
        else:
            self.signals.done.emit(result)


class _NotifyBridge(QObject):
    message = Signal(str, str)


QT_KEY_NAMES = {"equal": "=", "minus": "-", "delete": "Backspace", "backspace": "Backspace",
                "esc": "Esc", "escape": "Esc", "enter": "Enter", "return": "Return"}
MOD_NAMES = {"ctrl": "Ctrl", "option": "Alt", "shift": "Shift", "cmd": "Win"}


def qt_hotkey(spec: str) -> Optional[QKeySequence]:
    """Our hotkey spec → Qt key sequence (used only when global hotkeys fail)."""
    try:
        mods, key = parse_hotkey(spec)
    except ValueError:
        return None
    names = {"cmd": "Meta", "ctrl": "Ctrl", "option": "Alt", "shift": "Shift"}
    parts = [names[m] for m in ("ctrl", "option", "shift", "cmd") if m in mods]
    parts.append(QT_KEY_NAMES.get(key, key.upper() if len(key) == 1 else key.capitalize()))
    return QKeySequence("+".join(parts))


def pretty_hotkey(spec: str) -> str:
    try:
        mods, key = parse_hotkey(spec)
    except ValueError:
        return spec
    return "+".join([MOD_NAMES[m] for m in ("ctrl", "option", "shift", "cmd") if m in mods]
                    + [key.upper() if len(key) == 1 else key.capitalize()])


def _new_image_name(stem: str) -> str:
    # Unique per rule: two names can slugify to the same text ("Claim!"/"Claim?").
    return f"{slugify(stem)[:40]}_{uuid.uuid4().hex[:8]}"


def play_alert_sound() -> None:
    if IS_WIN:
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            return
        except Exception:  # noqa: BLE001
            pass
    QApplication.beep()


class MainWindow(QMainWindow):
    def __init__(self, platform: Platform, store: ProfileStore, settings: AppSettings, events: EventBus,
                 app: QApplication):
        super().__init__()
        self.platform = platform
        self.store = store
        self.settings = settings
        self.events = events
        self.app = app
        self.pool = QThreadPool.globalInstance()
        self.clock = getattr(platform, "clock", None) or RealClock()
        name = settings.last_profile if store.exists(settings.last_profile) else (store.list() or ["Default"])[0]
        self.profile: Profile = store.load(name)
        self.engine = MacroEngine(platform, self.profile, store.templates_dir(self.profile.name),
                                  clock=self.clock, events=events)
        self.hotkeys = platform.hotkey_listener()
        self.colors: Colors = apply_theme(app, self.profile.general.theme)
        self.binder = Binder(lambda: self.profile, self._on_profile_changed)
        self._save_timer = QTimer(self, singleShot=True, interval=400, timeout=self._save_profile)
        self._busy = False
        self._task_profile: Optional[Profile] = None
        self._last_snapshot: dict = {}
        self._shortcuts: list[QShortcut] = []
        self._calib_buttons: list[QPushButton] = []
        self._global_hotkeys = False

        self.setWindowTitle(f"{APP_NAME} {__version__}" + ("  —  SIMULATOR" if platform.is_simulated else ""))
        self._tray = None
        if hasattr(platform, "set_notify_handler"):
            self._setup_tray_notifications()
        self.setMinimumSize(1040, 700)
        self._build()
        self._load_profile_into_ui()
        self._install_hotkeys()

        self._poll = QTimer(self, interval=100, timeout=self._drain_events)
        self._poll.start()
        self._slow = QTimer(self, interval=1000, timeout=self._refresh_slow)
        self._slow.start()
        self._preview_timer = QTimer(self, interval=1000, timeout=self._refresh_preview)
        self._preview_timer.start()
        self._refresh_status()
        self._refresh_slow()
        if settings.window_geometry:
            try:
                self.restoreGeometry(bytes.fromhex(settings.window_geometry))
            except ValueError:
                pass
        if platform.is_simulated:
            self.banner.show_message("Simulator mode: a built-in model of the game is shown and no real mouse or "
                                     "keyboard input is sent. Use it to explore the app.", "info")

    # ======================================================================= layout
    def _build(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_header())
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.nav = QListWidget()
        self.nav.setObjectName("Nav")
        self.nav.setFixedWidth(180)
        self.pages = QStackedWidget()
        builders = {"Dashboard": self._page_dashboard, "Features": self._page_features,
                    "Calibration": self._page_calibration, "Statistics": self._page_statistics,
                    "Profiles": self._page_profiles, "Settings": self._page_settings, "Logs": self._page_logs}
        for title in PAGES:
            QListWidgetItem(title, self.nav)
            page = builders[title]()
            if title == "Logs":
                self.pages.addWidget(page)
                continue
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            self.pages.addWidget(scroll)
        self.nav.currentRowChanged.connect(self._on_page)
        self.nav.setCurrentRow(0)
        body.addWidget(self.nav)
        right = QVBoxLayout()
        right.setContentsMargins(16, 12, 16, 12)
        self.banner = Banner()
        right.addWidget(self.banner)
        right.addWidget(self.pages, 1)
        wrap = QWidget()
        wrap.setLayout(right)
        body.addWidget(wrap, 1)
        bw = QWidget()
        bw.setLayout(body)
        root.addWidget(bw, 1)
        self.setCentralWidget(central)

    def go_to(self, title: str) -> None:
        self.nav.setCurrentRow(PAGES.index(title))

    def _on_page(self, i: int) -> None:
        self.pages.setCurrentIndex(i)
        if PAGES[i] == "Statistics":
            self._refresh_statistics()

    def _build_header(self) -> QWidget:
        h = QFrame()
        h.setObjectName("Header")
        lay = QHBoxLayout(h)
        lay.setContentsMargins(16, 10, 16, 10)
        title = QLabel(APP_NAME)
        title.setObjectName("AppTitle")
        lay.addWidget(title)
        lay.addSpacing(12)
        self.status_pill = Pill("Stopped")
        self.status_pill.setToolTip("Application status")
        self.state_pill = Pill("—")
        self.state_pill.setToolTip("What the app currently recognises in the game")
        lay.addWidget(self.status_pill)
        lay.addWidget(self.state_pill)
        self.session_label = QLabel("0:00:00")
        self.session_label.setObjectName("Muted")
        self.session_label.setToolTip("Session duration (active time)")
        lay.addSpacing(8)
        lay.addWidget(self.session_label)
        lay.addStretch(1)
        self.start_btn = QPushButton("Start")
        self.start_btn.setObjectName("Primary")
        self.pause_btn = QPushButton("Pause")
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setObjectName("Danger")
        self.start_btn.clicked.connect(self.start_macro)
        self.pause_btn.clicked.connect(self.toggle_pause)
        self.stop_btn.clicked.connect(lambda: self.engine.stop("Stopped by user", join=False))
        for b in (self.start_btn, self.pause_btn, self.stop_btn):
            b.setMinimumWidth(84)
            lay.addWidget(b)
        self.estop_label = QLabel()
        self.estop_label.setObjectName("Muted")
        self.estop_label.setToolTip("Global emergency-stop hotkey")
        lay.addSpacing(8)
        lay.addWidget(self.estop_label)
        return h

    @staticmethod
    def _form(parent: Optional[QWidget] = None) -> QFormLayout:
        f = QFormLayout(parent) if parent is not None else QFormLayout()
        f.setFieldGrowthPolicy(QFormLayout.FieldsStayAtSizeHint)
        f.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        f.setHorizontalSpacing(18)
        f.setVerticalSpacing(8)
        return f

    @staticmethod
    def _title(text: str, sub: str = "") -> QWidget:
        w = QWidget()
        l = QVBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 4)
        t = QLabel(text)
        t.setObjectName("PageTitle")
        l.addWidget(t)
        if sub:
            s = QLabel(sub)
            s.setObjectName("Muted")
            s.setWordWrap(True)
            l.addWidget(s)
        return w

    @staticmethod
    def _muted(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("Muted")
        lbl.setWordWrap(True)
        return lbl

    def _check(self, path: str, text: str, tip: str = "") -> QCheckBox:
        cb = QCheckBox(text)
        if tip:
            cb.setToolTip(tip)
        return self.binder.bind(cb, path)

    def _calib_button(self, text: str, fn: Callable[[], None], primary: bool = False) -> QPushButton:
        b = QPushButton(text)
        if primary:
            b.setObjectName("Primary")
        b.clicked.connect(fn)
        self._calib_buttons.append(b)
        return b

    # -------------------------------------------------------------------- dashboard
    def _page_dashboard(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setSpacing(12)
        v.addWidget(self._title("Dashboard", "Sit at your practice table in Snipe For Animals and press Start. The "
                                             "game trains Range by itself; this app watches it and tells you when "
                                             "something needs you."))

        top = QHBoxLayout()
        rcard = Card("Training Monitor")
        self.range_big = QLabel("—")
        self.range_big.setObjectName("BigValue")
        self.range_area = self._muted("Range / next gate")
        self.range_bar = QProgressBar()
        self.range_bar.setRange(0, 1000)
        self.range_bar.setTextVisible(True)
        self.range_bar.setFormat("—")
        self.range_detail = self._muted("Calibrate the Range bar, then press Start.")
        rcard.lay.addWidget(self.range_big)
        rcard.lay.addWidget(self.range_area)
        rcard.lay.addWidget(self.range_bar)
        rcard.lay.addWidget(self.range_detail)
        top.addWidget(rcard, 3)

        scard = Card("Status")
        self.dash_status = QLabel()
        self.dash_status.setWordWrap(True)
        self.dash_status.setTextFormat(Qt.RichText)
        scard.lay.addWidget(self.dash_status)
        scard.lay.addStretch(1)
        top.addWidget(scard, 2)
        v.addLayout(top)

        grid = QGridLayout()
        grid.setSpacing(10)
        self.stat: dict[str, StatCard] = {}
        specs = [("gain", "Range gained", "Measured since Start (from the bar's text)"),
                 ("rate", "Range per minute", "Measured over the last few minutes"),
                 ("eta", "Next gate in", "Estimate: remaining Range ÷ measured rate"),
                 ("confidence", "Reading success", "Share of the last 50 bar readings that could be read"),
                 ("ok", "Successful actions", "Range readings + watcher responses"),
                 ("fail", "Failed actions", "Unreadable bar samples + failed watcher clicks"),
                 ("alerts", "Alerts sent", "Notifications for gates, stalls, disconnects and watchers"),
                 ("res", "CPU / memory", "This app's own use")]
        for i, (key, label, tip) in enumerate(specs):
            c = StatCard(label, tip)
            self.stat[key] = c
            grid.addWidget(c, i // 4, i % 4)
        v.addLayout(grid)

        bottom = QHBoxLayout()
        pcard = Card("Live view")
        self.preview = QLabel("Roblox is not being watched yet.")
        self.preview.setObjectName("Preview")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumSize(420, 236)
        pcard.lay.addWidget(self.preview)
        bottom.addWidget(pcard, 3)
        acard = Card("Recent activity")
        self.recent = LogView(max_lines=12)
        self.recent.setMinimumHeight(236)
        acard.lay.addWidget(self.recent)
        bottom.addWidget(acard, 2)
        v.addLayout(bottom)

        if self.platform.is_simulated:
            v.addWidget(self._sim_controls())
        v.addStretch(1)
        return page

    def _sim_controls(self) -> QWidget:
        card = Card("Simulator controls")
        row = QHBoxLayout()
        game = getattr(self.platform, "game", None)

        def act(fn):
            def run():
                if game is not None:
                    with game._lock:
                        fn(game)
            return run

        def rel(g):
            return g.clock.now() - g.t0

        buttons = (("Stop training", lambda g: setattr(g.o, "stop_training_at", rel(g))),
                   ("Resume training", lambda g: (setattr(g.o, "resume_training_at", rel(g)),
                                                  setattr(g.o, "stop_training_at", None),
                                                  setattr(g, "training", True))),
                   ("Disconnect (idle kick)", lambda g: setattr(g.o, "disconnect_at", rel(g))),
                   ("Reconnect", lambda g: (setattr(g.o, "reconnect_at", rel(g)), setattr(g.o, "disconnect_at", None),
                                            setattr(g, "disconnected", False))),
                   ("Show pop-up", lambda g: (setattr(g, "popups_closed", 0), setattr(g.o, "popup_at", rel(g)))),
                   ("Jump near gate", lambda g: setattr(g, "range", max(g.range, g.gate()[1] * 0.97))))
        for label, fn in buttons:
            b = QPushButton(label)
            b.clicked.connect(act(fn))
            row.addWidget(b)
        row.addStretch(1)
        card.lay.addLayout(row)
        card.lay.addWidget(self._muted("These change the built-in game model only."))
        return card

    # --------------------------------------------------------------------- features
    def _page_features(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setSpacing(12)
        v.addWidget(self._title("Features", "Each feature runs on its own and can be switched off. Only a watcher "
                                            "set to “Click it” ever sends input to Roblox."))

        tm = Card("Training Monitor")
        tm.lay.addWidget(self._muted(
            "Reads your Range and the next area's gate from the bar at the top of the screen while the game trains "
            "you at the practice table. It alerts you when a gate is reached, when Range stops rising, and when "
            "the bar disappears. It never clicks."))
        f = self._form()
        f.addRow(self._check("range.enabled", "Enabled"))
        f.addRow("Read the bar with", self.binder.bind(combo("range.reader", {
            "auto": "Text, then bar fill (recommended)", "ocr": "Text only (Windows OCR)", "bar": "Bar fill only"})))
        f.addRow("Check every", self.binder.bind(spin("range.sample_interval_s", 1, 0.5, " s")))
        f.addRow("Alert if Range is flat for at least", self.binder.bind(spin("range.stall_after_s", 0, 10, " s")))
        f.addRow("…and longer than", self.binder.bind(spin("range.stall_gap_factor", 1, 0.5, " × the usual gap")))
        f.addRow("Bar not visible after", self.binder.bind(spin("range.lost_after_s", 0, 5, " s")))
        f.addRow("Rate measured over", self.binder.bind(spin("range.rate_window_s", 0, 30, " s")))
        target = QLineEdit()
        target.setPlaceholderText("e.g. 15K, 2.5M (empty = off)")
        target.setMaximumWidth(240)
        target.editingFinished.connect(lambda w=target: self._set_target_range(w))
        self.target_edit = target
        f.addRow("Alert at my target Range", target)
        f.addRow(self._check("range.notify_gate", "Alert when a gate is reached / a new area unlocks"))
        f.addRow(self._check("range.notify_stall", "Alert when Range stops increasing"))
        f.addRow(self._check("range.pause_on_stall", "Also pause the app when Range stops increasing",
                             "Pausing stops watchers and alerts until you press Resume."))
        tm.lay.addLayout(f)
        v.addWidget(tm)

        dc = Card("Disconnect Watch")
        dc.lay.addWidget(self._muted(
            "Recognises Roblox's “Disconnected” message (by its text, or by an image you capture when OCR is not "
            "available) and alerts you. It never clicks Reconnect and never prevents Roblox's idle kick — rejoining "
            "is up to you."))
        f2 = self._form()
        f2.addRow(self._check("disconnect.enabled", "Enabled"))
        f2.addRow("Check every", self.binder.bind(spin("disconnect.check_interval_s", 0, 1, " s")))
        kw = QLineEdit()
        kw.setProperty("bindList", True)
        kw.setToolTip("Comma-separated words that identify the disconnect message")
        f2.addRow("Words to look for", self.binder.bind(kw, "disconnect.keywords"))
        dc.lay.addLayout(f2)
        v.addWidget(dc)

        wc = Card("Custom watchers")
        wc.lay.addWidget(self._muted(
            "Capture something from your own game screen and choose what happens when it appears again: notify "
            "you, play a sound, pause, or click it. Clicks only happen inside Roblox while it is the active window "
            "and after you have left the mouse alone; each rule has a confidence threshold, a cooldown and an "
            "hourly limit. Never set a watcher to click purchases, trades or anything that spends Robux."))
        wc.lay.addWidget(self._check("watchers.enabled", "Enabled"))
        self.rules_table = QTableWidget(0, 7)
        self.rules_table.setHorizontalHeaderLabels(["On", "Name", "When seen", "Confidence", "Cooldown (s)",
                                                    "Max / hour", "Search"])
        self.rules_table.verticalHeader().setVisible(False)
        self.rules_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.rules_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.rules_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.rules_table.setMinimumHeight(170)
        wc.lay.addWidget(self.rules_table)
        row = QHBoxLayout()
        for text, fn in (("Add rule…", self.add_watcher_rule), ("Re-capture image", self.recapture_watcher_rule),
                         ("Test selected", self.test_watcher_rule), ("Remove", self.remove_watcher_rule)):
            b = self._calib_button(text, fn)
            row.addWidget(b)
        row.addStretch(1)
        wc.lay.addLayout(row)
        self.watcher_preview = QLabel()
        self.watcher_preview.setObjectName("Preview")
        self.watcher_preview.setMinimumHeight(60)
        self.watcher_preview.setAlignment(Qt.AlignCenter)
        self.rules_table.itemSelectionChanged.connect(self._show_rule_image)
        wc.lay.addWidget(self.watcher_preview)
        v.addWidget(wc)

        nc = Card("What this app does not do")
        nc.lay.addWidget(self._muted(
            "It does not aim, shoot animals or pick targets, walk your character, buy, sell, trade or spend Robux, "
            "and it has no anti-AFK feature. It never reads or changes Roblox's memory, files or network traffic. "
            "These are deliberate limits (see the Features and Rules sections of the documentation)."))
        v.addWidget(nc)
        v.addStretch(1)
        return page

    def _set_target_range(self, w: QLineEdit) -> None:
        from ..vision.rangebar import parse_number
        import re
        text = w.text().strip().replace(" ", "")
        if not text:
            value = 0.0
        else:
            m = re.fullmatch(r"(\d+(?:[.,]\d+)*)([A-Za-z]{0,2})", text)
            try:
                if not m:
                    raise ValueError
                value, _ = parse_number(m.group(1), m.group(2))
            except ValueError:
                self.banner.show_message(f"“{w.text()}” is not a Range value (try 15K or 2.5M).", "warning")
                w.setText(format_range(self.profile.range.target_range) if self.profile.range.target_range else "")
                return
        if value != self.profile.range.target_range:
            self.profile.range.target_range = value
            self._changed("range.target_range")

    # ------------------------------------------------------------------ calibration
    def _page_calibration(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setSpacing(12)
        v.addWidget(self._title("Calibration", "Open Snipe For Animals, sit at the practice table so the Range bar is "
                                               "visible, then calibrate. Nothing is clicked here."))

        c1 = Card("1. Roblox window")
        self.window_status = self._muted("Not checked yet.")
        c1.lay.addWidget(self.window_status)
        c1.lay.addWidget(self._calib_button("Find Roblox window", self.find_window))
        v.addWidget(c1)

        c2 = Card("2. Range bar")
        c2.lay.addWidget(self._muted(
            "Automatic: reads the top of the window and finds the line that looks like “351 / 750”. Manual: drag "
            "a box tightly around the bar. If text recognition is unavailable on your PC, select the bar "
            "manually and click its filled part to sample the fill colour."))
        row = QHBoxLayout()
        row.addWidget(self._calib_button("Auto-calibrate", self.auto_calibrate_range, primary=True))
        row.addWidget(self._calib_button("Select the bar manually…", self.manual_calibrate_range))
        row.addWidget(self._calib_button("Sample fill colour…", self.sample_fill_color))
        row.addWidget(self._calib_button("Reset", self.reset_range_calibration))
        row.addStretch(1)
        c2.lay.addLayout(row)
        self.range_status = self._muted("Not calibrated yet.")
        c2.lay.addWidget(self.range_status)
        self.range_preview = QLabel()
        self.range_preview.setObjectName("Preview")
        self.range_preview.setMinimumHeight(70)
        self.range_preview.setAlignment(Qt.AlignCenter)
        c2.lay.addWidget(self.range_preview)
        f = self._form()
        f.addRow("Fill colour tolerance", self.binder.bind(spin("range.fill_tolerance", 0, 5)))
        c2.lay.addLayout(f)
        v.addWidget(c2)

        c3 = Card("3. Test detection")
        c3.lay.addWidget(self._muted("Runs every recogniser once on the current screen and shows what it found, "
                                     "without sending any input."))
        c3.lay.addWidget(self._calib_button("Test detection", self.test_detection, primary=True))
        self.detect_out = QLabel()
        self.detect_out.setWordWrap(True)
        self.detect_out.setTextInteractionFlags(Qt.TextSelectableByMouse)
        c3.lay.addWidget(self.detect_out)
        v.addWidget(c3)

        c4 = Card("Disconnect message image (only needed without OCR)")
        c4.lay.addWidget(self._muted("When Roblox shows its disconnect message, capture it once so it can be "
                                     "recognised on PCs where text recognition is unavailable."))
        row = QHBoxLayout()
        row.addWidget(self._calib_button("Capture disconnect message…", lambda: self.capture_template(
            "disconnect.template", "disconnect", "Drag a box around the disconnect message's title and text.",
            after=lambda _r: self._refresh_calibration_status())))
        row.addStretch(1)
        c4.lay.addLayout(row)
        self.disconnect_status = self._muted("")
        c4.lay.addWidget(self.disconnect_status)
        v.addWidget(c4)
        v.addStretch(1)
        return page

    # ------------------------------------------------------------------- statistics
    def _page_statistics(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setSpacing(12)
        v.addWidget(self._title("Statistics", "Everything here is measured during this session; nothing is "
                                              "estimated except the time to the next gate, which is labelled."))
        c = Card("Session")
        self.stats_table = QTableWidget(0, 2)
        self.stats_table.setHorizontalHeaderLabels(["Measurement", "Value"])
        self.stats_table.verticalHeader().setVisible(False)
        self.stats_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.stats_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.stats_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.stats_table.setMinimumHeight(420)
        c.lay.addWidget(self.stats_table)
        v.addWidget(c)
        e = Card("Error history")
        self.error_list = QListWidget()
        self.error_list.setMinimumHeight(140)
        e.lay.addWidget(self.error_list)
        v.addWidget(e)
        v.addStretch(1)
        return page

    # --------------------------------------------------------------------- profiles
    def _page_profiles(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.addWidget(self._title("Profiles", "A profile holds all settings, calibration and watcher images. Changes "
                                            "are saved automatically."))
        c = Card()
        self.profile_list = QListWidget()
        self.profile_list.setMinimumHeight(220)
        self.profile_list.itemDoubleClicked.connect(lambda it: self.switch_profile(it.data(Qt.UserRole)))
        c.lay.addWidget(self.profile_list)
        row = QHBoxLayout()
        for text, fn in (("Load", lambda: self.switch_profile(self._selected_profile())),
                         ("New…", self.new_profile), ("Duplicate…", self.duplicate_profile),
                         ("Rename…", self.rename_profile), ("Delete", self.delete_profile),
                         ("Import…", self.import_profile), ("Export…", self.export_profile),
                         ("Restore defaults", self.restore_defaults)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        c.lay.addLayout(row)
        self.profile_info = self._muted("")
        c.lay.addWidget(self.profile_info)
        v.addWidget(c)
        v.addStretch(1)
        return page

    # --------------------------------------------------------------------- settings
    def _page_settings(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setSpacing(12)
        v.addWidget(self._title("Settings"))

        hk = Card("Keyboard shortcuts")
        f = self._form()
        self.emergency_edit = QLineEdit()
        self.pause_edit = QLineEdit()
        for w, path in ((self.emergency_edit, "safety.emergency_hotkey"), (self.pause_edit, "safety.pause_hotkey")):
            w.setPlaceholderText("e.g. ctrl+alt+x")
            w.setMaximumWidth(240)
            w.editingFinished.connect(lambda w=w, p=path: self._set_hotkey(p, w))
        f.addRow("Emergency stop", self.emergency_edit)
        f.addRow("Pause / resume", self.pause_edit)
        hk.lay.addLayout(f)
        self.hotkey_status = self._muted("")
        hk.lay.addWidget(self.hotkey_status)
        v.addWidget(hk)

        ap = Card("Appearance and notifications")
        f = self._form()
        f.addRow("Theme", self.binder.bind(combo("general.theme", {"system": "Follow Windows", "light": "Light",
                                                                   "dark": "Dark"})))
        f.addRow(self._check("general.notifications", "Show Windows notifications for alerts"))
        f.addRow(self._check("general.sounds", "Play a sound for alerts"))
        ap.lay.addLayout(f)
        v.addWidget(ap)

        sf = Card("Safety")
        sf.lay.addWidget(self._muted("These limits apply to every input the app could send (only watcher clicks)."))
        f = self._form()
        f.addRow(self._check("safety.require_focus", "Only click while Roblox is the active window"))
        f.addRow(self._check("safety.mouse_override_enabled", "Wait while I am using the mouse"))
        f.addRow("Mouse movement that counts", self.binder.bind(spin("safety.mouse_override_px", 0, 1, " px")))
        f.addRow("Mouse must be still for", self.binder.bind(spin("safety.user_idle_before_input_s", 1, 0.5, " s")))
        f.addRow("Maximum clicks per second", self.binder.bind(spin("safety.max_clicks_per_sec", 1, 0.5)))
        f.addRow("Failed clicks in a row before pausing",
                 self.binder.bind(spin("safety.max_consecutive_failures", integer=True)))
        f.addRow("Errors allowed per 10 minutes", self.binder.bind(spin("safety.max_errors_per_10min", integer=True)))
        f.addRow("Stop if Roblox is gone for", self.binder.bind(spin("safety.window_missing_grace_s", 0, 1, " s")))
        f.addRow("Alert if loading longer than", self.binder.bind(spin("safety.loading_timeout_s", 0, 5, " s")))
        f.addRow("Stop after (0 = never)", self.binder.bind(spin("safety.max_session_minutes", 0, 10, " min")))
        sf.lay.addLayout(f)
        v.addWidget(sf)

        cp = Card("Capture and performance")
        f = self._form()
        f.addRow("Check the screen every", self.binder.bind(spin("general.idle_tick_s", 2, 0.05, " s")))
        f.addRow("Analysis width", self.binder.bind(spin("general.classify_max_width", integer=True)))
        names = QLineEdit()
        names.setProperty("bindList", True)
        names.setToolTip("Process or window names that identify Roblox (comma-separated)")
        f.addRow("Game window names", self.binder.bind(names, "general.game_owner_names"))
        cp.lay.addLayout(f)
        cp.lay.addWidget(self._muted("Lower values react faster but use more CPU. The Range bar is read on its own "
                                     "schedule (Features → Training Monitor)."))
        v.addWidget(cp)

        lg = Card("Logs and diagnostics")
        f = self._form()
        f.addRow("Log detail", self.binder.bind(combo("general.log_level", {"DEBUG": "Debug (most)", "INFO": "Normal",
                                                                            "WARNING": "Warnings only"})))
        f.addRow(self._check("general.save_diagnostic_screenshots",
                             "Save a screenshot of the game when something goes wrong (kept on this PC, last 50)"))
        lg.lay.addLayout(f)
        row = QHBoxLayout()
        for text, fn in (("Open logs folder", lambda: self._open_path(paths.logs_dir())),
                         ("Export diagnostics…", self.export_diagnostics),
                         ("Delete diagnostic screenshots", self.clear_diagnostics),
                         ("Run self-test", self.run_self_test),
                         ("Open practice simulator", self.open_simulator)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        lg.lay.addLayout(row)
        v.addWidget(lg)

        ab = Card("About")
        ab.lay.addWidget(self._muted(
            f"{APP_NAME} {__version__} — an unofficial fan tool, not affiliated with Roblox Corporation or Marde "
            f"Studios. It sends no data anywhere: no analytics, telemetry or network requests. Settings: "
            f"{paths.app_support_dir()}  ·  Logs: {paths.logs_dir()}"))
        row = QHBoxLayout()
        reset = QPushButton("Reset all settings in this profile")
        reset.clicked.connect(self.restore_defaults)
        row.addWidget(reset)
        row.addStretch(1)
        ab.lay.addLayout(row)
        v.addWidget(ab)
        v.addStretch(1)
        return page

    # ------------------------------------------------------------------------- logs
    def _page_logs(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.addWidget(self._title("Logs", "Timestamps, state changes and errors. The log never contains your "
                                        "keystrokes, passwords or other programs' content."))
        self.logview = LogView()
        v.addWidget(self.logview, 1)
        row = QHBoxLayout()
        for text, fn in (("Clear view", lambda: self.logview.clear()),
                         ("Open logs folder", lambda: self._open_path(paths.logs_dir())),
                         ("Export diagnostics…", self.export_diagnostics)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        return page

    # ================================================================ profile ↔ UI
    def _load_profile_into_ui(self) -> None:
        self.binder.load()
        self.logview.colors = self.colors
        self.recent.colors = self.colors
        s = self.profile.safety
        self.emergency_edit.setText(s.emergency_hotkey)
        self.pause_edit.setText(s.pause_hotkey)
        tr = self.profile.range.target_range
        self.target_edit.setText(format_range(tr) if tr else "")
        self._refresh_rules_table()
        self._refresh_profiles_list()
        self._refresh_calibration_status()

    def _on_profile_changed(self, path: str) -> None:
        if path == "general.theme":
            self.colors = apply_theme(self.app, self.profile.general.theme)
            self.logview.colors = self.colors
            self.recent.colors = self.colors
            self._refresh_status()
        if path == "general.log_level":
            logging.getLogger("sfa_macro").setLevel(self.profile.general.log_level)
        self._changed(path)

    def _changed(self, path: str = "") -> None:
        self.engine.set_profile(self.profile, self.store.templates_dir(self.profile.name))
        self._save_timer.start()
        if path.startswith("range") or path.startswith("disconnect"):
            self._refresh_calibration_status()

    def _save_profile(self) -> None:
        try:
            self.store.save(self.profile)
        except OSError as e:
            self.banner.show_message(f"Could not save the profile: {e}", "error")

    def _set_hotkey(self, path: str, w: QLineEdit) -> None:
        from .binding import get_path, set_path
        spec = w.text().strip().lower().replace(" ", "")
        try:
            parse_hotkey(spec)
        except ValueError as e:
            self.banner.show_message(f"“{w.text()}” is not a valid shortcut: {e}", "warning")
            w.setText(get_path(self.profile, path))
            return
        if spec != get_path(self.profile, path):
            set_path(self.profile, path, spec)
            self._changed(path)
            self._install_hotkeys()

    @property
    def library(self) -> TemplateLibrary:
        return TemplateLibrary(self.store.templates_dir(self.profile.name))

    # ===================================================================== control
    def start_macro(self) -> None:
        if self.engine.is_alive():
            return
        warnings = validate_profile(self.profile)
        if warnings:
            res = QMessageBox.question(self, "Check settings", "\n\n".join(warnings) + "\n\nStart anyway?",
                                       QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if res != QMessageBox.Yes:
                return
        self._save_profile()
        self.engine.set_profile(self.profile, self.store.templates_dir(self.profile.name))
        self.engine.start()
        self.banner.show_message(
            f"Monitoring started. You can use other programs; Roblox just must not be minimized. Press "
            f"{pretty_hotkey(self.profile.safety.emergency_hotkey)} at any time to stop.", "info")

    def toggle_pause(self) -> None:
        if not self.engine.is_alive():
            return
        if self.engine.control.pause_event.is_set():
            self.engine.resume()
        else:
            self.engine.pause("Paused by user")

    def emergency_stop(self) -> None:
        """Same path as the global hotkey."""
        self.engine.emergency_stop()

    def _install_hotkeys(self) -> None:
        s = self.profile.safety
        try:
            self.hotkeys.stop()
        except Exception:  # noqa: BLE001
            pass
        bindings, parsed = {}, []
        for spec, fn in ((s.emergency_hotkey, self.engine.emergency_stop), (s.pause_hotkey, self.engine.toggle_pause)):
            try:
                hk = parse_hotkey(spec)
            except ValueError as e:
                self.banner.show_message(f"Shortcut '{spec}' is invalid: {e}", "warning")
                continue
            if hk in parsed:
                # Emergency stop is bound first and must never be replaced by pause.
                self.banner.show_message(f"The pause shortcut '{spec}' is the same as the emergency stop, so it "
                                         "was not set. Choose a different one.", "warning")
                continue
            parsed.append(hk)
            bindings[spec] = fn
        ok = self.hotkeys.start(bindings) if bindings else False
        self._global_hotkeys = ok
        for sc in self._shortcuts:
            sc.setEnabled(False)
            sc.deleteLater()
        self._shortcuts = []
        # Fallback only: with RegisterHotKey active, Windows delivers the key to us
        # once; binding it in Qt as well would run each action twice.
        for spec, fn in ({} if ok else bindings).items():
            seq = qt_hotkey(spec)
            if seq is not None:
                sc = QShortcut(seq, self)
                sc.setContext(Qt.ApplicationShortcut)
                sc.activated.connect(fn)
                self._shortcuts.append(sc)
        em = pretty_hotkey(s.emergency_hotkey)
        self.estop_label.setText(f"Emergency stop: {em}" + ("" if ok else " (window only)"))
        if ok:
            self.hotkey_status.setText(f"Global shortcuts active: {em} stops, {pretty_hotkey(s.pause_hotkey)} pauses "
                                       "or resumes, from any program.")
        else:
            self.hotkey_status.setText("Global shortcuts are NOT active (another program may already use them; "
                                       "choose different ones). They still work while this window is focused.")

    # ===================================================================== events
    def _drain_events(self) -> None:
        for ev in self.events.drain(500):
            if ev.kind == "log":
                level, text = ev.data
                self.logview.append_line(text, level)
                if level in ("WARNING", "ERROR", "CRITICAL") or "Range:" in text or "Gate" in text:
                    self.recent.append_line(text, level)
            elif ev.kind == "status":
                self._refresh_status()
                reason = ev.data.get("reason")
                if ev.data["status"] == "Error" and reason:
                    self.banner.show_message(reason, "error")
            elif ev.kind == "state":
                self._refresh_status()
            elif ev.kind == "stats":
                self._last_snapshot = ev.data
                self._refresh_stats()
            elif ev.kind == "notify":
                d = ev.data
                self.banner.show_message(f"{d.get('title')}: {d.get('message')}", d.get("level", "info"))
            elif ev.kind == "sound":
                if self.profile.general.sounds:
                    play_alert_sound()

    def _refresh_status(self) -> None:
        alive = self.engine.is_alive()
        st = self.engine.status.value if alive or self.engine.status == EngineStatus.ERROR else "Stopped"
        if self.engine.last_reason == "EMERGENCY STOP" and not alive:
            st = "Emergency stopped"
        self.status_pill.set_state(st, STATUS_COLORS.get(st, "err" if "Emergency" in st else "muted"), self.colors)
        state = self.engine.state.value if alive else "—"
        self.state_pill.set_state(state, "info" if alive else "muted", self.colors)
        self.start_btn.setEnabled(not alive)
        self.stop_btn.setEnabled(alive)
        self.pause_btn.setEnabled(alive)
        self.pause_btn.setText("Resume" if self.engine.status == EngineStatus.PAUSED and alive else "Pause")
        for b in self._calib_buttons:
            b.setEnabled(not alive and not self._busy)

    def _refresh_stats(self) -> None:
        s = self._last_snapshot
        if not s:
            return
        r = (s.get("info") or {}).get("range") or {}
        cur, gate = r.get("current"), r.get("gate")
        if cur is not None and r.get("source") == "ocr":
            self.range_big.setText(f"{format_range(cur)}  /  {format_range(gate)}")
            self.range_area.setText(f"Range toward {r.get('area') or 'the next area'}")
        elif cur is not None and gate and gate > 1:
            self.range_big.setText(f"≈ {format_range(cur)}  /  {format_range(gate)}")
            self.range_area.setText(f"Estimated from the bar fill toward {r.get('area') or 'the next area'} "
                                    "(text not readable right now)")
        elif cur is not None:
            self.range_big.setText(f"{r.get('fraction', 0):.1%}")
            self.range_area.setText("Bar fill (text not readable, so no numbers)")
        frac = r.get("fraction")
        self.range_bar.setValue(int((frac or 0) * 1000))
        self.range_bar.setFormat("—" if frac is None else f"{frac:.1%}")
        quiet = r.get("quiet_s")
        detail = []
        if quiet is not None:
            detail.append(f"last change {fmt_duration(quiet)} ago "
                          f"(alert after {fmt_duration(r.get('stall_threshold_s'))})")
        if r.get("text"):
            detail.append(f"read “{r['text']}”")
        if detail:
            self.range_detail.setText(" · ".join(detail))
        rate, eta, gain = r.get("rate_per_min"), r.get("eta_s"), r.get("gained")
        self.stat["gain"].set(format_range(gain) if gain is not None else "—")
        fpm = r.get("fraction_per_min")
        self.stat["rate"].set(format_range(rate) if rate is not None else
                              f"{fpm:.1%} of bar" if fpm is not None else
                              "measuring…" if cur is not None else "—")
        self.stat["eta"].set(("≈ " + fmt_duration(eta)) if eta is not None else "—")
        conf = r.get("read_success")
        self.stat["confidence"].set("—" if conf is None else f"{conf:.0%}")
        self.stat["ok"].set(str(s.get("readings_ok", 0) + s.get("watcher_actions", 0)))
        self.stat["fail"].set(str(s.get("readings_failed", 0) + s.get("failures", 0)))
        self.stat["alerts"].set(str(s.get("notifications", 0)))
        cpu, rss = s.get("cpu_percent"), s.get("rss_mb")
        self.stat["res"].set(f"{'—' if cpu is None else f'{cpu:.0f}%'} / {'—' if rss is None else f'{rss:.0f} MB'}")
        if PAGES[self.pages.currentIndex()] == "Statistics":
            self._refresh_statistics()

    def _refresh_statistics(self) -> None:
        s = self._last_snapshot or {}
        r = (s.get("info") or {}).get("range") or {}

        def f(v, kind=""):
            if v is None:
                return "—"
            if kind == "range":
                return format_range(v)
            if kind == "dur":
                return fmt_duration(v)
            if kind == "pct":
                return f"{v:.0%}"
            return str(v)

        ok, bad = s.get("readings_ok", 0), s.get("readings_failed", 0)
        rows = [("Session time (active)", f(s.get("active_s"), "dur")),
                ("Session time (since Start)", f(s.get("elapsed_s"), "dur")),
                ("Range now", f(r.get("current"), "range")),
                ("Next gate", f(r.get("gate"), "range") + (f" ({r['area']})" if r.get("area") else "")),
                ("Range gained", f(r.get("gained"), "range")),
                ("Range per minute (measured)", f(r.get("rate_per_min"), "range")),
                ("Time to next gate (estimate at the measured rate)", f(r.get("eta_s"), "dur")),
                ("Gates reached", f(s.get("gates", 0))),
                ("Times Range stopped increasing", f(s.get("stalls", 0))),
                ("Disconnects seen", f(s.get("disconnects", 0))),
                ("Bar readings: read / not read",
                 f"{ok} / {bad}" + (f"  ({ok / (ok + bad):.0%} read)" if ok + bad else "")),
                ("Readings that did not fit (ignored as misreads)", f(s.get("readings_rejected", 0))),
                ("Misreads fixed by a second OCR pass", f(s.get("readings_corrected", 0))),
                ("Watcher matches / responses", f"{s.get('watcher_matches', 0)} / {s.get('watcher_actions', 0)}"),
                ("Clicks sent", f(s.get("clicks", 0))),
                ("Clicks held back (not focused / mouse in use)", f(s.get("skipped_inputs", 0))),
                ("Failed actions / errors", f"{s.get('failures', 0)} / {s.get('errors', 0)}"),
                ("Alerts sent", f(s.get("notifications", 0))),
                ("Screen captures", f(s.get("captures", 0))),
                ("Capture rate", "—" if s.get("capture_fps") is None else f"{s['capture_fps']:.1f} per second"),
                ("CPU (this app)", "—" if s.get("cpu_percent") is None else f"{s['cpu_percent']:.0f}%"),
                ("Memory (this app)", "—" if s.get("rss_mb") is None else f"{s['rss_mb']:.0f} MB")]
        for state, secs in sorted((s.get("state_seconds") or {}).items(), key=lambda kv: -kv[1]):
            rows.append((f"Time in state: {state}", fmt_duration(secs)))
        t = self.stats_table
        t.setRowCount(len(rows))
        for i, (k, val) in enumerate(rows):
            t.setItem(i, 0, QTableWidgetItem(k))
            t.setItem(i, 1, QTableWidgetItem(val))
        self.error_list.clear()
        for ts, msg in reversed(s.get("errors_recent") or []):
            self.error_list.addItem(f"{time.strftime('%H:%M:%S', time.localtime(ts))}  {msg}")
        if not self.error_list.count():
            self.error_list.addItem("No errors this session.")

    def _refresh_slow(self) -> None:
        self.session_label.setText(fmt_duration(self.engine.stats.active()))
        self._refresh_status()
        self._refresh_dash_status()

    def _refresh_dash_status(self) -> None:
        alive = self.engine.is_alive()
        c = self.colors

        def row(label, value, color=None):
            col = getattr(c, color) if color else c.text
            return f"<p style='margin:2px 0'><span style='color:{c.muted}'>{label}</span>&nbsp;&nbsp;" \
                   f"<b style='color:{col}'>{value}</b></p>"

        try:
            win = self.platform.find_game_window(self.profile.general.game_owner_names,
                                                 self.profile.general.window_title_bar_pt)
            minimized = win is None and self.platform.game_minimized(self.profile.general.game_owner_names)
        except Exception:  # noqa: BLE001
            win, minimized = None, False
        if win is not None:
            conn = (f"found ({win.w:.0f}×{win.h:.0f}" + (", full screen" if win.fullscreen else "") + ")", "ok")
        else:
            conn = ("minimized", "warn") if minimized else ("not found — open Roblox", "err")
        st = self.engine.status.value if alive else ("Emergency stopped" if self.engine.last_reason == "EMERGENCY STOP"
                                                      else "Stopped")
        active = [m.name for m in self.engine.modules if m.active()]
        rc = self.profile.range
        calibrated = rc.region is not None and rc.region.is_valid()
        html = (row("Application", st, STATUS_COLORS.get(st, "err" if "Emergency" in st else None))
                + row("Roblox", *conn)
                + row("Game state", self.engine.state.value if alive else "—")
                + row("Active features", ", ".join(active) if active else "none")
                + row("Range bar", "calibrated" if calibrated else "not calibrated", "ok" if calibrated else "warn")
                + row("Text recognition", "available" if self.platform.supports_ocr else "not available",
                      "ok" if self.platform.supports_ocr else "warn")
                + row("Emergency stop", pretty_hotkey(self.profile.safety.emergency_hotkey)
                      + (" (global)" if self._global_hotkeys else " (this window only)"),
                      "ok" if self._global_hotkeys else "warn"))
        if self.engine.last_reason and not alive:
            html += f"<p style='color:{c.muted}'>Last stop: {self.engine.last_reason}</p>"
        self.dash_status.setText(html)

    def _refresh_preview(self) -> None:
        if PAGES[self.pages.currentIndex()] != "Dashboard":
            return
        f = self.engine.snapshot_frame() if self.engine.is_alive() else None
        if f is None:
            return
        pm = np_to_pixmap(f.image)
        self.preview.setPixmap(pm.scaled(self.preview.width() - 4, self.preview.height() - 4, Qt.KeepAspectRatio,
                                         Qt.SmoothTransformation))

    def _refresh_calibration_status(self) -> None:
        rc = self.profile.range
        if rc.region is not None and rc.region.is_valid():
            r = rc.region
            txt = (f"Calibrated: the bar is at {r.x:.0%} from the left and {r.y:.0%} from the top "
                   f"({r.w:.0%} × {r.h:.0%} of the window)")
            if rc.calib_width:
                txt += f", set on a {rc.calib_width}×{rc.calib_height} window"
            txt += f". Fill colour: {'sampled' if rc.fill_color else 'not sampled'}."
            self.range_status.setText(txt)
        else:
            self.range_status.setText("Not calibrated yet.")
        self.disconnect_status.setText("Image captured." if self.profile.disconnect.template.is_set()
                                       else "No image captured (not needed while text recognition works).")

    # ===================================================================== background steps
    def _run(self, fn: Callable[[], Any], done: Callable[[Any], None], busy_text: str = "") -> None:
        if self._busy:
            return
        self._busy = True
        self._refresh_status()
        if busy_text:
            self.banner.show_message(busy_text, "info")
        task = _Task(fn)
        self._task_done_cb = done
        self._task_profile = self.profile
        task.signals.done.connect(self._on_task_done)
        task.signals.failed.connect(self._on_task_failed)
        self._task_ref = task
        self.pool.start(task)

    @Slot(object)
    def _on_task_done(self, res) -> None:
        self._busy = False
        self._refresh_status()
        if self._task_profile is not self.profile:
            self.banner.show_message("The profile changed while the step was running; its result was discarded.",
                                     "warning")
            return
        try:
            self._task_done_cb(res)
        except Exception as e:  # noqa: BLE001
            log.exception("calibration step failed")
            self.banner.show_message(f"{e.__class__.__name__}: {e}", "error")

    @Slot(str)
    def _on_task_failed(self, msg: str) -> None:
        self._busy = False
        self._refresh_status()
        self.banner.show_message(msg, "error")

    def find_window(self) -> None:
        def done(frame):
            w = frame.window
            self.window_status.setText(f"Found: {w.w:.0f}×{w.h:.0f}" + (" (full screen)" if w.fullscreen else "")
                                       + f" at ({w.x:.0f}, {w.y:.0f}).")
            self._show_on(self.range_preview, frame.image, 120)
        self._run(lambda: cal.capture_full(self.platform, self.profile), done, "Looking for Roblox…")

    def _show_on(self, label: QLabel, img, max_h: int = 0) -> None:
        pm = np_to_pixmap(img)
        h = max_h or label.height()
        label.setPixmap(pm.scaled(max(60, label.width() - 6), h, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _apply_range_cal(self, c: "cal.RangeCalibration", frame=None) -> None:
        cal.apply_range_calibration(self.profile, c)
        self._changed("range.region")
        if c.reading is not None:
            msg = f"Range bar calibrated ({c.method}). Read: “{c.reading.text}”."
            self.banner.show_message(msg, "info")
        else:
            self.banner.show_message("Range bar area saved, but it could not be read yet. " + " ".join(c.notes),
                                     "warning")
        if frame is not None:
            self._show_on(self.range_preview, cal.crop(frame, c.region), 70)

    def auto_calibrate_range(self) -> None:
        def work():
            c = cal.auto_calibrate_range(self.platform, self.profile)
            return c, cal.capture_full(self.platform, self.profile)
        self._run(work, lambda res: self._apply_range_cal(*res), "Looking for the Range bar…")

    def manual_calibrate_range(self) -> None:
        def done(frame):
            dlg = SelectDialog(frame.image, "Select the Range bar",
                               "Drag a box tightly around the Range bar, including its numbers.", parent=self)
            if dlg.exec() and dlg.region():
                region = dlg.region()

                def work():
                    return cal.manual_range_region(self.platform, self.profile, frame, region), frame
                QTimer.singleShot(0, lambda: self._run(work, lambda res: self._apply_range_cal(*res),
                                                       "Testing the selected area…"))
        self._run(lambda: cal.capture_full(self.platform, self.profile), done, "Capturing the screen…")

    def sample_fill_color(self) -> None:
        def done(frame):
            dlg = SelectDialog(frame.image, "Sample the fill colour",
                               "Click on the coloured (filled) part of the Range bar, away from its text.",
                               mode="point", parent=self)
            if dlg.exec() and dlg.picked_pixel():
                px, py = dlg.picked_pixel()
                self.profile.range.fill_color = cal.sample_color(frame, px, py)
                self._changed("range.fill_color")
                self.banner.show_message(f"Fill colour sampled: {self.profile.range.fill_color} (blue, green, red).",
                                         "info")
        self._run(lambda: cal.capture_full(self.platform, self.profile), done, "Capturing the screen…")

    def reset_range_calibration(self) -> None:
        rc = self.profile.range
        rc.region, rc.fill_color, rc.calib_width, rc.calib_height = None, None, 0, 0
        self.range_preview.clear()
        self._changed("range.region")
        self.banner.show_message("Range bar calibration cleared.", "info")

    def test_detection(self) -> None:
        def done(rep: "cal.DetectionReport"):
            self.detect_out.setText("<br>".join(rep.lines()))
            if rep.range_region is not None:
                self._show_on(self.range_preview, cal.crop(rep.frame, rep.range_region), 70)
        self._run(lambda: cal.detection_report(self.platform, self.profile, self.library), done,
                  "Testing detection (nothing is clicked)…")

    def capture_template(self, path: str, name: str, instructions: str, after: Optional[Callable] = None) -> None:
        from .binding import set_path

        def done(frames):
            dlg = SelectDialog(frames[-1].image, "Capture image", instructions, parent=self)
            if dlg.exec() and dlg.region():
                ref = cal.save_template(self.library, name, frames, dlg.region())
                set_path(self.profile, path, ref)
                self._changed(path)
                if after:
                    after(ref)
                self.banner.show_message("Image captured and saved to the profile.", "info")
        self._run(lambda: [cal.capture_full(self.platform, self.profile)], done, "Capturing the screen…")

    # ------------------------------------------------------------------ watcher rules
    def _refresh_rules_table(self) -> None:
        t = self.rules_table
        t.blockSignals(True)
        t.setRowCount(0)
        for i, r in enumerate(self.profile.watchers.rules):
            t.insertRow(i)
            on = QCheckBox()
            on.setChecked(r.enabled)
            on.toggled.connect(lambda v, rule=r: self._set_rule(rule, "enabled", bool(v)))
            cell = QWidget()
            cl = QHBoxLayout(cell)
            cl.setContentsMargins(8, 0, 0, 0)
            cl.addWidget(on)
            t.setCellWidget(i, 0, cell)
            name = QTableWidgetItem(r.name + ("" if r.template.is_set() else "  (no image)"))
            name.setFlags(name.flags() & ~Qt.ItemIsEditable)
            t.setItem(i, 1, name)
            act = QComboBox()
            act.setMinimumWidth(130)
            for a, label in (("notify", "Notify me"), ("sound", "Play a sound"), ("pause", "Pause"),
                             ("click", "Click it")):
                act.addItem(label, a)
            act.setCurrentIndex(max(0, act.findData(r.action)))
            act.currentIndexChanged.connect(lambda _i, w=act, rule=r: self._set_rule(rule, "action", w.currentData()))
            t.setCellWidget(i, 2, act)
            for col, attr, lo, hi, dec in ((3, "threshold", 0.3, 0.99, 2), (4, "cooldown_s", 1, 86400, 0)):
                sp = QDoubleSpinBox()
                sp.setObjectName("Compact")
                sp.setRange(lo, hi)
                sp.setDecimals(dec)
                sp.setSingleStep(0.01 if dec else 5)
                sp.setValue(getattr(r, attr))
                sp.valueChanged.connect(lambda v, rule=r, a=attr: self._set_rule(rule, a, float(v)))
                t.setCellWidget(i, col, sp)
            mx = QSpinBox()
            mx.setObjectName("Compact")
            mx.setRange(1, 3600)
            mx.setValue(r.max_actions_per_hour)
            mx.valueChanged.connect(lambda v, rule=r: self._set_rule(rule, "max_actions_per_hour", int(v)))
            t.setCellWidget(i, 5, mx)
            where = QComboBox()
            where.setMinimumWidth(130)
            where.addItem("Near capture spot", False)
            where.addItem("Whole window", True)
            where.setCurrentIndex(1 if r.search_whole_window else 0)
            where.currentIndexChanged.connect(
                lambda _i, w=where, rule=r: self._set_rule(rule, "search_whole_window", bool(w.currentData())))
            t.setCellWidget(i, 6, where)
        t.blockSignals(False)

    def _set_rule(self, rule: WatcherRule, attr: str, value) -> None:
        if attr == "action" and value == "click" and rule.action != "click":
            res = QMessageBox.question(
                self, "Let this rule click?",
                f"“{rule.name}” will click the matched image inside Roblox (only while Roblox is the active window "
                "and the mouse is idle). Never use this for purchases, trades or anything that spends Robux.\n\n"
                "Allow clicking?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if res != QMessageBox.Yes:
                self._refresh_rules_table()
                return
        setattr(rule, attr, value)
        self._changed("watchers")

    def add_watcher_rule(self) -> None:
        name, ok = QInputDialog.getText(self, "New watcher", "Name (e.g. “New dummy banner”):")
        if not ok or not name.strip():
            return
        name = name.strip()
        if any(r.name == name for r in self.profile.watchers.rules):
            QMessageBox.warning(self, "Name in use", "A rule with this name already exists.")
            return
        self.profile.watchers.rules.append(WatcherRule(name=name))
        idx = len(self.profile.watchers.rules) - 1
        self._refresh_rules_table()
        self.capture_template(f"watchers.rules.{idx}.template", _new_image_name(f"watcher_{name}"),
                              f"Drag a box around the thing to look for (“{name}”). Keep it tight and include "
                              "distinctive text or shapes, not changing numbers.",
                              after=lambda ref: self._refresh_rules_table())

    def _selected_rule_index(self) -> Optional[int]:
        rows = {i.row() for i in self.rules_table.selectedIndexes()}
        return min(rows) if rows else None

    def _show_rule_image(self) -> None:
        i = self._selected_rule_index()
        self.watcher_preview.clear()
        if i is None:
            return
        img = self.library.load(self.profile.watchers.rules[i].template)
        if img is not None:
            self._show_on(self.watcher_preview, img, 60)

    def recapture_watcher_rule(self) -> None:
        i = self._selected_rule_index()
        if i is None:
            return
        rule = self.profile.watchers.rules[i]
        stem = Path(rule.template.file).stem if rule.template.file else _new_image_name(f"watcher_{rule.name}")
        self.capture_template(f"watchers.rules.{i}.template", stem, f"Drag a box around “{rule.name}”.",
                              after=lambda ref: self._refresh_rules_table())

    def test_watcher_rule(self) -> None:
        i = self._selected_rule_index()
        if i is None:
            self.banner.show_message("Select a rule first.", "info")
            return
        rule = self.profile.watchers.rules[i]

        def work():
            from ..vision.screen import downscale_frame
            from ..vision.templates import TemplateMatcher, to_gray
            frame = downscale_frame(cal.capture_full(self.platform, self.profile),
                                    self.profile.general.classify_max_width)
            tpl = self.library.load(rule.template)
            if tpl is None:
                raise RuntimeError("This rule has no image yet.")
            search = None if rule.search_whole_window or rule.template.region is None \
                else rule.template.region.expanded(0.5)
            m = TemplateMatcher().find(frame, tpl, rule.template, search, 0.0, gray=to_gray(frame.image))
            return m

        def done(m):
            if m is None:
                self.banner.show_message(f"“{rule.name}”: not found on screen.", "info")
            else:
                verdict = "would respond" if m.score >= rule.threshold else "below the threshold, would not respond"
                self.banner.show_message(f"“{rule.name}”: best match confidence {m.score:.2f} "
                                         f"(threshold {rule.threshold:.2f}) — {verdict}. Nothing was clicked.", "info")
        self._run(work, done, "Testing the rule (nothing is clicked)…")

    def remove_watcher_rule(self) -> None:
        i = self._selected_rule_index()
        if i is None:
            return
        rule = self.profile.watchers.rules.pop(i)
        if rule.template.file and not any(r.template.file == rule.template.file for r in self.profile.watchers.rules):
            self.library.delete(rule.template.file)     # refuses paths outside the profile
        self._refresh_rules_table()
        self.watcher_preview.clear()
        self._changed("watchers")

    # ----------------------------------------------------------------------- profiles
    def _refresh_profiles_list(self) -> None:
        self.profile_list.clear()
        for n in self.store.list():
            it = QListWidgetItem(n + ("   (current)" if n == self.profile.name else ""))
            it.setData(Qt.UserRole, n)
            self.profile_list.addItem(it)
        self.profile_info.setText(f"Current profile: {self.profile.name} — saved in "
                                  f"{self.store.profile_dir(self.profile.name)}")

    def _selected_profile(self) -> Optional[str]:
        it = self.profile_list.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _block_if_busy(self) -> bool:
        if self._busy:
            self.banner.show_message("Wait for the current calibration step to finish first.", "warning")
            return True
        if self.engine.is_alive():
            self.banner.show_message("Stop monitoring before changing profiles.", "warning")
            return True
        return False

    def switch_profile(self, name: Optional[str], save_current: bool = True) -> None:
        if not name or self._block_if_busy():
            return
        self._save_timer.stop()
        if save_current:
            self._save_profile()
        self.profile = self.store.load(name)
        self.settings.last_profile = name
        self.settings.save()
        self.engine.set_profile(self.profile, self.store.templates_dir(name))
        self.colors = apply_theme(self.app, self.profile.general.theme)
        logging.getLogger("sfa_macro").setLevel(self.profile.general.log_level)
        self._load_profile_into_ui()
        self._install_hotkeys()
        self.banner.show_message(f"Loaded profile “{name}”.", "info")

    def _ask_name(self, title: str, default: str = "") -> Optional[str]:
        name, ok = QInputDialog.getText(self, title, "Profile name:", text=default)
        if not ok or not name.strip():
            return None
        name = name.strip()
        if self.store.exists(name):
            QMessageBox.warning(self, "Name in use", f"A profile called “{name}” already exists.")
            return None
        return name

    def new_profile(self) -> None:
        if self._block_if_busy():
            return
        name = self._ask_name("New profile")
        if name:
            self.store.save(Profile(name=name))
            self.switch_profile(name)

    def duplicate_profile(self) -> None:
        src = self._selected_profile() or self.profile.name
        name = self._ask_name("Duplicate profile", f"{src} copy")
        if name:
            self._save_profile()
            self.store.copy(src, name)
            self._refresh_profiles_list()

    def rename_profile(self) -> None:
        src = self._selected_profile() or self.profile.name
        if self._block_if_busy():
            return
        name = self._ask_name("Rename profile", src)
        if name:
            self._save_profile()
            self.store.rename(src, name)
            if src == self.profile.name:
                self.switch_profile(name, save_current=False)   # the old one no longer exists on disk
            self._refresh_profiles_list()

    def delete_profile(self) -> None:
        name = self._selected_profile()
        if not name:
            return
        if name == self.profile.name:
            QMessageBox.information(self, "In use", "Load a different profile before deleting this one.")
            return
        if self._block_if_busy():
            return
        if QMessageBox.question(self, "Delete profile", f"Delete “{name}” and its calibration images?") \
                == QMessageBox.Yes:
            self.store.delete(name)
            self._refresh_profiles_list()

    def import_profile(self) -> None:
        if self._block_if_busy():
            return
        fn, _ = QFileDialog.getOpenFileName(self, "Import profile", str(Path.home()), "Profile archive (*.zip)")
        if fn:
            try:
                p = self.store.import_zip(Path(fn))
            except Exception as e:  # noqa: BLE001 - shown to the user
                QMessageBox.warning(self, "Import refused", f"This profile was not imported:\n\n{e}")
                return
            self._refresh_profiles_list()
            extra = ""
            if self.store.last_import_notes:
                extra = (" For safety, these watcher rules were set to “notify” instead of “click”: "
                         + ", ".join(self.store.last_import_notes) + ".")
            self.banner.show_message(f"Imported profile “{p.name}”. Load it from the list to use it.{extra}", "info")

    def export_profile(self) -> None:
        name = self._selected_profile() or self.profile.name
        fn, _ = QFileDialog.getSaveFileName(self, "Export profile", str(Path.home() / f"{slugify(name)}.zip"),
                                            "Profile archive (*.zip)")
        if fn:
            self._save_profile()
            dest = Path(fn)
            if dest.suffix.lower() != ".zip":
                dest = dest.with_name(dest.name + ".zip")
            out = self.store.export_zip(name, dest)
            self.banner.show_message(f"Exported to {out}", "info")

    def restore_defaults(self) -> None:
        if self._block_if_busy():
            return
        if QMessageBox.question(self, "Restore defaults",
                                f"Reset every setting in “{self.profile.name}” to its default? Calibration and "
                                "watcher rules are cleared too.") != QMessageBox.Yes:
            return
        name = self.profile.name
        self.profile = Profile(name=name)
        self._save_profile()
        self.engine.set_profile(self.profile, self.store.templates_dir(name))
        self.colors = apply_theme(self.app, self.profile.general.theme)
        self._load_profile_into_ui()
        self._install_hotkeys()
        self.banner.show_message("Settings restored to defaults.", "info")

    # ------------------------------------------------------------------------- misc
    def export_diagnostics(self) -> None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        fn, _ = QFileDialog.getSaveFileName(self, "Export diagnostics",
                                            str(Path.home() / f"sfa-macro-diagnostics-{stamp}.zip"), "Zip (*.zip)")
        if not fn:
            return
        self._save_profile()
        try:
            out = export_diagnostics_zip(Path(fn), self.store.profile_dir(self.profile.name) / "profile.json")
        except OSError as e:
            self.banner.show_message(f"Could not export diagnostics: {e}", "error")
            return
        self.banner.show_message(f"Diagnostics exported to {out}. It contains the logs, your current profile's "
                                 "settings and saved game screenshots — check it before sharing.", "info")

    def clear_diagnostics(self) -> None:
        n = 0
        for f in paths.diagnostics_dir().glob("*"):
            if f.suffix in (".png", ".json") and f.is_file():
                f.unlink(missing_ok=True)
                n += 1
        self.banner.show_message(f"Deleted {n} diagnostic files.", "info")

    def open_simulator(self) -> None:
        """A second window running on the built-in model of the game, with its own
        profiles, to try calibration and alerts without Roblox. It sends no input
        to anything else."""
        import subprocess
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--simulate"]
        else:
            cmd = [sys.executable, "-m", "sfa_macro", "--simulate"]
        env = dict(os.environ)
        env.pop(paths.ENV_OVERRIDE, None)
        try:
            subprocess.Popen(cmd, env=env, close_fds=True)
        except OSError as e:
            self.banner.show_message(f"Could not start the simulator: {e}", "error")
            return
        self.banner.show_message("The practice simulator opens in a separate window. It uses its own profiles.",
                                 "info")

    def run_self_test(self) -> None:
        def work():
            lines = [f"Platform: {self.platform.describe()}", f"Global shortcuts active: {self._global_hotkeys}"]
            win = self.platform.find_game_window(self.profile.general.game_owner_names,
                                                 self.profile.general.window_title_bar_pt)
            if win is None:
                lines.append("Roblox window: NOT FOUND (open Snipe For Animals and run this again)")
                return lines
            lines.append(f"Roblox window: {win.w:.0f}×{win.h:.0f} at ({win.x:.0f},{win.y:.0f}), "
                         f"full screen={win.fullscreen}, active={self.platform.is_frontmost(win)}")
            t0 = time.perf_counter()
            for _ in range(10):
                f = self.platform.capture(win)
            each_ms = (time.perf_counter() - t0) * 100       # 10 captures: s / 10 * 1000
            lines.append(f"Full-window capture: {f.width}×{f.height} px, {each_ms:.1f} ms each")
            lines.append(f"Text recognition available: {self.platform.supports_ocr}")
            if self.platform.supports_ocr:
                t0 = time.perf_counter()
                texts = self.platform.ocr(f.image)
                lines.append(f"Text recognition: {len(texts)} lines in {(time.perf_counter() - t0) * 1000:.0f} ms")
            rc = self.profile.range
            if rc.region is not None and rc.region.is_valid():
                t0 = time.perf_counter()
                r = cal.read_region(self.platform, f, rc.region, self.profile)
                lines.append(f"Range bar: {'read ' + repr(r.text) if r else 'NOT readable'} "
                             f"({(time.perf_counter() - t0) * 1000:.0f} ms)")
            return lines

        def done(lines):
            for ln in lines:
                log.info("Self-test: %s", ln)
            QMessageBox.information(self, "Self-test", "\n".join(lines))
        self._run(work, done, "Running self-test (nothing is clicked)…")

    def _setup_tray_notifications(self) -> None:
        """Windows notifications go through a tray icon (shown only while the app runs)."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self._tray = QSystemTrayIcon(self.app.windowIcon(), self)
        self._tray.setToolTip(APP_NAME)
        self._tray.activated.connect(lambda _reason: (self.showNormal(), self.raise_(), self.activateWindow()))
        self._tray.show()
        self._notify_bridge = _NotifyBridge()
        self._notify_bridge.message.connect(
            lambda title, text: self._tray.showMessage(title, text, QSystemTrayIcon.Information, 8000))
        # Called from the engine thread; the signal hops to the GUI thread.
        self.platform.set_notify_handler(self._notify_bridge.message.emit)

    def _open_path(self, p: Path) -> None:
        if IS_WIN:
            os.startfile(str(p))  # type: ignore[attr-defined]  # opens Explorer
        else:
            self.banner.show_message(str(p), "info")

    def closeEvent(self, e) -> None:
        if self.engine.is_alive():
            self.engine.stop("Application closed")
        try:
            self.hotkeys.stop()
        except Exception:  # noqa: BLE001
            pass
        if self._tray is not None:
            self.platform.set_notify_handler(None)
            self._tray.hide()
        close = getattr(self.platform, "close", None)
        if close is not None:
            close()
        self._save_timer.stop()
        self._save_profile()
        self.settings.window_geometry = bytes(self.saveGeometry()).hex()
        self.settings.last_profile = self.profile.name
        try:
            self.settings.save()
        except OSError:
            pass
        super().closeEvent(e)


def export_diagnostics_zip(dest: Path, profile_json: Optional[Path] = None) -> Path:
    """Logs + diagnostic screenshots + the current profile, into one zip (local file only)."""
    if dest.suffix.lower() != ".zip":
        dest = dest.with_name(dest.name + ".zip")
    logs = paths.logs_dir()
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(logs.glob("*.log*")):
            if f.is_file():
                z.write(f, f"logs/{f.name}")
        for f in sorted(paths.diagnostics_dir().glob("*")):
            if f.is_file() and f.suffix in (".png", ".json"):
                z.write(f, f"diagnostics/{f.name}")
        if profile_json is not None and profile_json.is_file():
            z.write(profile_json, "profile.json")
        z.writestr("about.txt", f"{APP_NAME} {__version__}\nPython {sys.version}\nPlatform {sys.platform}\n")
    return dest
