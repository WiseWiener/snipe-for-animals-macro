"""Reusable widgets."""
from __future__ import annotations

import html
import time
from typing import Optional

import cv2
import numpy as np
from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QPlainTextEdit,
                               QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from ..config import Region
from .theme import Colors


def np_to_pixmap(img: np.ndarray) -> QPixmap:
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    qimg = QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888).copy()
    return QPixmap.fromImage(qimg)


def fmt_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "—"
    s = int(max(0, seconds))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}"


class Card(QFrame):
    def __init__(self, title: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(14, 12, 14, 12)
        self.lay.setSpacing(8)
        if title:
            t = QLabel(title)
            t.setObjectName("CardTitle")
            self.lay.addWidget(t)


class StatCard(QFrame):
    def __init__(self, label: str, tooltip: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(2)
        self.value = QLabel("—")
        self.value.setObjectName("StatValue")
        self.label = QLabel(label)
        self.label.setObjectName("StatLabel")
        lay.addWidget(self.value)
        lay.addWidget(self.label)
        if tooltip:
            self.setToolTip(tooltip)
        self.setMinimumWidth(140)

    def set(self, text: str) -> None:
        self.value.setText(text)


class Pill(QLabel):
    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setObjectName("Pill")
        self.setAlignment(Qt.AlignCenter)

    def set_state(self, text: str, color: str, colors: Colors) -> None:
        self.setText(text)
        fg = getattr(colors, color, colors.muted)
        self.setStyleSheet(f"QLabel#Pill {{ color: {fg}; border: 1px solid {fg}; }}")


class Banner(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Banner")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 8, 8)
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        close = QPushButton("Dismiss")
        close.clicked.connect(self.hide)
        lay.addWidget(self.text, 1)
        lay.addWidget(close)
        self.hide()

    def show_message(self, message: str, level: str = "info") -> None:
        self.setProperty("level", level)
        self.style().unpolish(self)
        self.style().polish(self)
        stamp = time.strftime("%H:%M:%S")
        self.text.setText(f"<b>{stamp}</b> — {html.escape(message)}")
        self.show()


class LogView(QPlainTextEdit):
    def __init__(self, parent=None, max_lines: int = 2000):
        super().__init__(parent)
        self.setObjectName("Log")
        self.setReadOnly(True)
        self.setMaximumBlockCount(max_lines)
        self.colors: Optional[Colors] = None

    def append_line(self, text: str, level: str = "INFO") -> None:
        fmt = QTextCharFormat()
        if self.colors:
            col = {"WARNING": self.colors.warn, "ERROR": self.colors.err, "CRITICAL": self.colors.err,
                   "DEBUG": self.colors.muted}.get(level, self.colors.text)
            fmt.setForeground(QColor(col))
        at_bottom = self.verticalScrollBar().value() >= self.verticalScrollBar().maximum() - 4
        cur = QTextCursor(self.document())
        cur.movePosition(QTextCursor.End)
        if not self.document().isEmpty():
            cur.insertBlock()
        cur.insertText(text, fmt)
        if at_bottom:
            self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())


class ImageCanvas(QWidget):
    """Shows an image scaled to fit; supports rectangle selection and point picking."""

    region_changed = Signal()
    point_picked = Signal(float, float)

    def __init__(self, image: np.ndarray, mode: str = "rect", parent=None):
        super().__init__(parent)
        self.image = image
        self.pix = np_to_pixmap(image)
        self.mode = mode
        self._start: Optional[QPoint] = None
        self._rect: Optional[QRect] = None   # in image pixels
        self._point: Optional[QPoint] = None
        self.overlays: list[tuple[Region, str]] = []
        self.setMouseTracking(True)
        if mode != "view":
            self.setCursor(Qt.CrossCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def sizeHint(self) -> QSize:
        return QSize(min(1100, self.pix.width()), min(700, self.pix.height()))

    def _geom(self) -> tuple[float, int, int]:
        k = min(self.width() / self.pix.width(), self.height() / self.pix.height())
        ox = int((self.width() - self.pix.width() * k) / 2)
        oy = int((self.height() - self.pix.height() * k) / 2)
        return k, ox, oy

    def _to_img(self, p: QPoint) -> QPoint:
        k, ox, oy = self._geom()
        x = int((p.x() - ox) / k)
        y = int((p.y() - oy) / k)
        return QPoint(min(max(x, 0), self.pix.width() - 1), min(max(y, 0), self.pix.height() - 1))

    def mousePressEvent(self, e):
        if self.mode == "view":
            return
        p = self._to_img(e.position().toPoint())
        if self.mode == "point":
            self._point = p
            self.point_picked.emit(p.x() / self.pix.width(), p.y() / self.pix.height())
        else:
            self._start = p
            self._rect = QRect(p, p)
        self.update()

    def mouseMoveEvent(self, e):
        if self._start is not None and self.mode == "rect":
            self._rect = QRect(self._start, self._to_img(e.position().toPoint())).normalized()
            self.update()

    def mouseReleaseEvent(self, e):
        if self._start is not None:
            self._start = None
            self.region_changed.emit()

    def region(self) -> Optional[Region]:
        if self._rect is None or self._rect.width() < 4 or self._rect.height() < 4:
            return None
        r = self._rect
        return Region.from_pixels(r.x(), r.y(), r.width(), r.height(), self.pix.width(), self.pix.height())

    def set_region(self, region: Optional[Region]) -> None:
        if region is None:
            self._rect = None
        else:
            x, y, w, h = region.to_pixels(self.pix.width(), self.pix.height())
            self._rect = QRect(x, y, w, h)
        self.update()

    def picked_pixel(self) -> Optional[tuple[int, int]]:
        return None if self._point is None else (self._point.x(), self._point.y())

    def paintEvent(self, e):
        p = QPainter(self)
        k, ox, oy = self._geom()
        target = QRect(ox, oy, int(self.pix.width() * k), int(self.pix.height() * k))
        p.drawPixmap(target, self.pix)

        def to_w(x, y):
            return int(ox + x * k), int(oy + y * k)

        for reg, label in self.overlays:
            x, y, w, h = reg.to_pixels(self.pix.width(), self.pix.height())
            x0, y0 = to_w(x, y)
            p.setPen(QPen(QColor("#3ecf7a"), 2))
            p.drawRect(x0, y0, int(w * k), int(h * k))
            p.drawText(x0 + 3, y0 - 4, label)
        if self._rect is not None:
            x0, y0 = to_w(self._rect.x(), self._rect.y())
            p.setPen(QPen(QColor("#ffcc00"), 2, Qt.DashLine))
            p.drawRect(x0, y0, int(self._rect.width() * k), int(self._rect.height() * k))
        if self._point is not None:
            x0, y0 = to_w(self._point.x(), self._point.y())
            p.setPen(QPen(QColor("#ff4d4d"), 2))
            p.drawLine(x0 - 10, y0, x0 + 10, y0)
            p.drawLine(x0, y0 - 10, x0, y0 + 10)
        p.end()


class SelectDialog(QDialog):
    """Modal dialog: draw a rectangle (mode='rect') or click a point (mode='point')."""

    def __init__(self, image: np.ndarray, title: str, instructions: str, mode: str = "rect",
                 initial: Optional[Region] = None, overlays=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        lay = QVBoxLayout(self)
        tip = QLabel(instructions)
        tip.setWordWrap(True)
        lay.addWidget(tip)
        self.canvas = ImageCanvas(image, mode)
        self.canvas.overlays = overlays or []
        if initial is not None and mode == "rect":
            self.canvas.set_region(initial)
        lay.addWidget(self.canvas, 1)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)
        ok = self.buttons.button(QDialogButtonBox.Ok)
        ok.setEnabled(initial is not None)
        self.canvas.region_changed.connect(lambda: ok.setEnabled(self.canvas.region() is not None))
        self.canvas.point_picked.connect(lambda *_: ok.setEnabled(True))
        self.picked: Optional[tuple[float, float]] = None
        self.canvas.point_picked.connect(lambda fx, fy: setattr(self, "picked", (fx, fy)))
        self.resize(1000, 720)
        # Each dialog holds a full-resolution screenshot. Free it once the caller
        # has read the result: deletion is deferred to the next event-loop pass,
        # i.e. after the code that called exec() has finished with it.
        self.finished.connect(lambda _r: QTimer.singleShot(0, self.deleteLater))

    def region(self) -> Optional[Region]:
        return self.canvas.region()

    def picked_pixel(self) -> Optional[tuple[int, int]]:
        """The clicked point in image pixels (``mode='point'``), or ``None``."""
        return self.canvas.picked_pixel()
