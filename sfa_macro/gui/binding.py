"""Two-way binding between widgets and profile fields (dotted paths)."""
from __future__ import annotations

import dataclasses
from typing import Any, Callable, Optional

from PySide6.QtWidgets import QCheckBox, QComboBox, QDoubleSpinBox, QLineEdit, QSpinBox, QWidget

from ..config import Profile


def _step(obj: Any, part: str) -> Any:
    return obj[int(part)] if isinstance(obj, list) else getattr(obj, part)


def resolve_path(obj: Any, path: str) -> tuple[Any, str]:
    """Walk a dotted path; numeric parts index into lists (``watchers.rules.0.template``)."""
    parts = path.split(".")
    for p in parts[:-1]:
        obj = _step(obj, p)
    return obj, parts[-1]


def get_path(obj: Any, path: str) -> Any:
    o, name = resolve_path(obj, path)
    return _step(o, name)


def set_path(obj: Any, path: str, value: Any) -> None:
    o, name = resolve_path(obj, path)
    if isinstance(o, list):
        o[int(name)] = value
    else:
        setattr(o, name, value)


def field_meta(path: str) -> dict:
    """Metadata (min/max/choices) of a profile field, looked up on the dataclass types."""
    cls: Any = Profile
    parts = path.split(".")
    for p in parts[:-1]:
        f = {x.name: x for x in dataclasses.fields(cls)}[p]
        cls = type(f.default_factory()) if f.default_factory is not dataclasses.MISSING else type(f.default)
    f = {x.name: x for x in dataclasses.fields(cls)}[parts[-1]]
    return dict(f.metadata)


def spin(path: str, decimals: Optional[int] = None, step: Optional[float] = None, suffix: str = "",
         integer: bool = False) -> QWidget:
    meta = field_meta(path)
    lo, hi = meta.get("min", 0), meta.get("max", 1e9)
    if integer:
        w = QSpinBox()
        w.setRange(int(lo), int(hi))
    else:
        w = QDoubleSpinBox()
        w.setDecimals(decimals if decimals is not None else (3 if hi <= 1 else 2))
        w.setRange(float(lo), float(hi))
        w.setSingleStep(step if step is not None else (0.01 if hi <= 1 else 0.1))
    if suffix:
        w.setSuffix(suffix)
    w.setProperty("bindPath", path)
    w.setKeyboardTracking(False)
    return w


def combo(path: str, labels: Optional[dict[str, str]] = None) -> QComboBox:
    w = QComboBox()
    for value in field_meta(path).get("choices", ()):
        w.addItem((labels or {}).get(value, value), value)
    w.setProperty("bindPath", path)
    return w


class Binder:
    def __init__(self, get_profile: Callable[[], Profile], on_change: Callable[[str], None]):
        self.get_profile = get_profile
        self.on_change = on_change
        self.items: list[tuple[QWidget, str]] = []
        self._loading = False

    def bind(self, widget: QWidget, path: Optional[str] = None) -> QWidget:
        path = path or widget.property("bindPath")
        self.items.append((widget, path))
        if isinstance(widget, QCheckBox):
            widget.toggled.connect(lambda v, p=path: self._set(p, bool(v)))
        elif isinstance(widget, QSpinBox):
            widget.valueChanged.connect(lambda v, p=path: self._set(p, int(v)))
        elif isinstance(widget, QDoubleSpinBox):
            widget.valueChanged.connect(lambda v, p=path: self._set(p, float(v)))
        elif isinstance(widget, QComboBox):
            widget.currentIndexChanged.connect(lambda i, w=widget, p=path: self._set(p, w.itemData(i)))
        elif isinstance(widget, QLineEdit) and widget.property("bindList"):
            widget.editingFinished.connect(lambda w=widget, p=path: self._set_list(p, w))
        elif isinstance(widget, QLineEdit):
            widget.editingFinished.connect(lambda w=widget, p=path: self._set(p, w.text().strip()))
        else:
            raise TypeError(f"cannot bind {type(widget).__name__}")
        return widget

    def _set_list(self, path: str, w: QLineEdit) -> None:
        """Comma-separated text → list of names; an empty entry restores the saved list."""
        items = [part.strip() for part in w.text().split(",") if part.strip()]
        if not items:
            w.setText(", ".join(get_path(self.get_profile(), path)))
            return
        self._set(path, items)

    def _set(self, path: str, value: Any) -> None:
        if self._loading:
            return
        prof = self.get_profile()
        if get_path(prof, path) == value:
            return
        set_path(prof, path, value)
        self.on_change(path)

    def load(self) -> None:
        prof = self.get_profile()
        self._loading = True
        try:
            for w, path in self.items:
                v = get_path(prof, path)
                w.blockSignals(True)
                try:
                    if isinstance(w, QCheckBox):
                        w.setChecked(bool(v))
                    elif isinstance(w, (QSpinBox, QDoubleSpinBox)):
                        w.setValue(v)
                    elif isinstance(w, QComboBox):
                        i = w.findData(v)
                        w.setCurrentIndex(max(0, i))
                    elif isinstance(w, QLineEdit):
                        w.setText(", ".join(map(str, v)) if isinstance(v, list) else str(v))
                finally:
                    w.blockSignals(False)
        finally:
            self._loading = False
