"""Light / dark themes (Fusion style + palette + a small stylesheet)."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication, QStyleFactory


@dataclass(frozen=True)
class Colors:
    bg: str
    surface: str
    surface2: str
    border: str
    text: str
    muted: str
    accent: str
    accent_text: str
    ok: str
    warn: str
    err: str
    info: str


LIGHT = Colors(bg="#f4f5f7", surface="#ffffff", surface2="#eef0f3", border="#d9dce1", text="#1d2330",
               muted="#6b7280", accent="#d9770b", accent_text="#ffffff", ok="#1f9d55", warn="#b7791f",
               err="#d64545", info="#2f6fde")
DARK = Colors(bg="#14171c", surface="#1c2027", surface2="#252a33", border="#323844", text="#e6e8ec",
              muted="#9aa1ad", accent="#f5a142", accent_text="#14171c", ok="#3ecf7a", warn="#f0b44c",
              err="#ff6b6b", info="#6ea8ff")


def system_is_dark() -> bool:
    hints = QGuiApplication.styleHints()
    try:
        return hints.colorScheme() == Qt.ColorScheme.Dark
    except AttributeError:  # Qt < 6.5
        return QGuiApplication.palette().color(QPalette.Window).lightness() < 128


def resolve(mode: str) -> Colors:
    if mode == "dark":
        return DARK
    if mode == "light":
        return LIGHT
    return DARK if system_is_dark() else LIGHT


def _arrow_images(c: Colors) -> dict[str, str]:
    """Render small arrow PNGs in the theme's text colour (QSS cannot draw arrows itself)."""
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QPainter, QPixmap, QPolygonF

    from .. import paths
    folder = paths.app_support_dir() / "theme"
    folder.mkdir(parents=True, exist_ok=True)
    out = {}
    for name, pts in (("up", [(1, 7), (5, 2), (9, 7)]), ("down", [(1, 3), (5, 8), (9, 3)])):
        f = folder / f"arrow-{name}-{c.text.lstrip('#')}.png"
        if not f.exists():
            pm = QPixmap(20, 20)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c.text))
            p.drawPolygon(QPolygonF([QPointF(x * 2, y * 2) for x, y in pts]))
            p.end()
            pm.save(str(f), "PNG")
        out[name] = f.as_posix()
    return out


def apply_theme(app: QApplication, mode: str) -> Colors:
    c = resolve(mode)
    app.setStyle(QStyleFactory.create("Fusion"))
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(c.bg))
    pal.setColor(QPalette.WindowText, QColor(c.text))
    pal.setColor(QPalette.Base, QColor(c.surface))
    pal.setColor(QPalette.AlternateBase, QColor(c.surface2))
    pal.setColor(QPalette.Text, QColor(c.text))
    pal.setColor(QPalette.Button, QColor(c.surface2))
    pal.setColor(QPalette.ButtonText, QColor(c.text))
    pal.setColor(QPalette.Highlight, QColor(c.accent))
    pal.setColor(QPalette.HighlightedText, QColor(c.accent_text))
    pal.setColor(QPalette.ToolTipBase, QColor(c.surface))
    pal.setColor(QPalette.ToolTipText, QColor(c.text))
    pal.setColor(QPalette.PlaceholderText, QColor(c.muted))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor(c.muted))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(c.muted))
    pal.setColor(QPalette.Disabled, QPalette.WindowText, QColor(c.muted))
    app.setPalette(pal)
    app.setStyleSheet(stylesheet(c, _arrow_images(c)))
    return c


def stylesheet(c: Colors, arrows: dict[str, str]) -> str:
    up, down = arrows["up"], arrows["down"]
    return f"""
    QWidget {{ font-size: 13px; }}
    QFrame#Header {{ background: {c.surface}; border-bottom: 1px solid {c.border}; }}
    QLabel#AppTitle {{ font-size: 17px; font-weight: 600; }}
    QLabel#Muted, QLabel[muted="true"] {{ color: {c.muted}; }}
    QLabel#PageTitle {{ font-size: 20px; font-weight: 600; padding: 2px 0 6px 0; }}
    QListWidget#Nav {{ background: {c.surface}; border: none; border-right: 1px solid {c.border};
                       padding: 8px 6px; outline: 0; }}
    QListWidget#Nav::item {{ padding: 9px 12px; border-radius: 7px; margin: 1px 0; }}
    QListWidget#Nav::item:selected {{ background: {c.surface2}; color: {c.text}; font-weight: 600; }}
    QListWidget#Nav::item:hover:!selected {{ background: {c.surface2}; }}
    QFrame#Card {{ background: {c.surface}; border: 1px solid {c.border}; border-radius: 10px; }}
    QLabel#CardTitle {{ font-weight: 600; font-size: 14px; }}
    QLabel#StatValue {{ font-size: 22px; font-weight: 600; }}
    QLabel#StatLabel {{ color: {c.muted}; font-size: 12px; }}
    QPushButton {{ background: {c.surface2}; border: 1px solid {c.border}; border-radius: 7px;
                   padding: 6px 14px; color: {c.text}; }}
    QPushButton:hover {{ border-color: {c.accent}; }}
    QPushButton:disabled {{ color: {c.muted}; border-color: {c.border}; }}
    QPushButton#Primary {{ background: {c.accent}; color: {c.accent_text}; border: 1px solid {c.accent};
                           font-weight: 600; }}
    QPushButton#Primary:disabled {{ background: {c.surface2}; color: {c.muted}; border-color: {c.border}; }}
    QPushButton#Danger {{ color: {c.err}; border-color: {c.err}; font-weight: 600; }}
    QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTableWidget {{
        background: {c.surface}; border: 1px solid {c.border}; border-radius: 6px; padding: 4px 6px; }}
    QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border-color: {c.accent}; }}
    QAbstractSpinBox {{ padding-right: 22px; min-height: 22px; min-width: 110px; }}
    QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{
        subcontrol-origin: border; width: 20px; border: none; border-left: 1px solid {c.border};
        background: {c.surface2}; }}
    QAbstractSpinBox::up-button {{ subcontrol-position: top right; border-top-right-radius: 6px; }}
    QAbstractSpinBox::down-button {{ subcontrol-position: bottom right; border-bottom-right-radius: 6px; }}
    QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover {{ background: {c.border}; }}
    QAbstractSpinBox::up-arrow {{ image: url("{up}"); width: 9px; height: 9px; }}
    QAbstractSpinBox::down-arrow {{ image: url("{down}"); width: 9px; height: 9px; }}
    QAbstractSpinBox#Compact {{ min-width: 52px; }}
    QComboBox {{ padding-right: 24px; min-height: 22px; min-width: 190px; }}
    QLineEdit {{ min-width: 240px; min-height: 22px; }}
    QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right; width: 22px;
        border: none; }}
    QComboBox::down-arrow {{ image: url("{down}"); width: 10px; height: 10px; }}
    QComboBox QAbstractItemView {{ background: {c.surface}; border: 1px solid {c.border};
        selection-background-color: {c.accent}; selection-color: {c.accent_text}; }}
    QPlainTextEdit#Log {{ font-family: "Cascadia Mono", Consolas, "DejaVu Sans Mono", monospace; font-size: 12px; }}
    QProgressBar {{ background: {c.surface2}; border: 1px solid {c.border}; border-radius: 7px; min-height: 16px;
                    text-align: center; color: {c.text}; }}
    QProgressBar::chunk {{ background: {c.accent}; border-radius: 6px; }}
    QLabel#BigValue {{ font-size: 30px; font-weight: 700; }}
    QLabel#Preview {{ background: {c.surface2}; border: 1px solid {c.border}; border-radius: 8px; }}
    QGroupBox {{ border: 1px solid {c.border}; border-radius: 10px; margin-top: 14px; padding: 12px 10px 10px 10px;
                 background: {c.surface}; }}
    QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 4px; font-weight: 600; }}
    QFrame#Banner {{ border-radius: 8px; padding: 2px; }}
    QFrame#Banner[level="info"] {{ background: {c.surface2}; border: 1px solid {c.info}; }}
    QFrame#Banner[level="warning"] {{ background: {c.surface2}; border: 1px solid {c.warn}; }}
    QFrame#Banner[level="error"] {{ background: {c.surface2}; border: 1px solid {c.err}; }}
    QLabel#Pill {{ border-radius: 10px; padding: 3px 10px; font-weight: 600; font-size: 12px; }}
    QScrollArea {{ border: none; background: transparent; }}
    QScrollArea > QWidget > QWidget {{ background: transparent; }}
    QHeaderView::section {{ background: {c.surface2}; border: none; padding: 4px; }}
    """


STATUS_COLORS = {"Running": "ok", "Waiting": "warn", "Paused": "warn", "Stopped": "muted",
                 "Stopping": "muted", "Error": "err"}
