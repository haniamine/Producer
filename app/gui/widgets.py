"""Reusable themed widgets."""
from __future__ import annotations

from typing import Callable, Iterable

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QButtonGroup, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QPlainTextEdit,
    QPushButton, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from app.gui import icons
from app.gui.theme_manager import ThemeManager


def hbox(*widgets, spacing: int = 8, margins=(0, 0, 0, 0), stretch_at: int | None = None) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(spacing)
    lay.setContentsMargins(*margins)
    for i, w in enumerate(widgets):
        if w is None:
            lay.addStretch(1)
        elif isinstance(w, int):
            lay.addSpacing(w)
        elif hasattr(w, "addWidget") and not isinstance(w, QWidget):
            lay.addLayout(w)
        else:
            lay.addWidget(w)
    if stretch_at is not None:
        lay.setStretch(stretch_at, 1)
    return lay


def vbox(*widgets, spacing: int = 8, margins=(0, 0, 0, 0)) -> QVBoxLayout:
    lay = QVBoxLayout()
    lay.setSpacing(spacing)
    lay.setContentsMargins(*margins)
    for w in widgets:
        if w is None:
            lay.addStretch(1)
        elif isinstance(w, int):
            lay.addSpacing(w)
        elif hasattr(w, "addWidget") and not isinstance(w, QWidget):
            lay.addLayout(w)
        else:
            lay.addWidget(w)
    return lay


def label(text: str = "", obj: str | None = None, wrap: bool = False, selectable: bool = False) -> QLabel:
    lb = QLabel(text)
    if obj:
        lb.setObjectName(obj)
    lb.setWordWrap(wrap)
    if selectable:
        lb.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lb


def button(text: str, kind: str | None = None, icon_name: str | None = None,
           on_click: Callable | None = None, tooltip: str | None = None) -> QPushButton:
    b = ThemedButton(text, icon_name, kind)
    if on_click:
        b.clicked.connect(on_click)
    if tooltip:
        b.setToolTip(tooltip)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


class ThemedButton(QPushButton):
    def __init__(self, text: str, icon_name: str | None, kind: str | None):
        super().__init__(text)
        self._icon_name = icon_name
        self._kind = kind
        if kind:
            self.setProperty("kind", kind)
        if icon_name:
            self.setIconSize(QSize(16, 16))
            ThemeManager.instance().changed.connect(self._refresh)
            self._refresh()

    def set_icon_name(self, name: str) -> None:
        self._icon_name = name
        self._refresh()

    def sizeHint(self):
        s = super().sizeHint()
        return QSize(s.width() + 8, s.height())

    def _refresh(self, *_):
        if not self._icon_name:
            return
        t = ThemeManager.instance().t
        color = t["on_accent"] if self._kind == "primary" else (t["danger"] if self._kind == "danger" else t["text"])
        ic = icons.icon(self._icon_name, color, 16)
        ic.addPixmap(icons.pixmap(self._icon_name, t["muted"], 16), ic.Mode.Disabled)
        self.setIcon(ic)


class IconButton(QToolButton):
    """Flat icon button that recolours with the theme."""

    def __init__(self, icon_name: str, tooltip: str = "", size: int = 16, color_token: str = "text",
                 on_click: Callable | None = None, checkable: bool = False):
        super().__init__()
        self._icon_name = icon_name
        self._size = size
        self._token = color_token
        self.setToolTip(tooltip)
        self.setIconSize(QSize(size, size))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setCheckable(checkable)
        if on_click:
            self.clicked.connect(on_click)
        ThemeManager.instance().changed.connect(self._refresh)
        self._refresh()

    def set_icon_name(self, name: str) -> None:
        self._icon_name = name
        self._refresh()

    def _refresh(self, *_):
        t = ThemeManager.instance().t
        self.setIcon(icons.icon(self._icon_name, t[self._token], self._size, active_color=t["accent"]))


class Card(QFrame):
    def __init__(self, parent: QWidget | None = None, sub: bool = False, padding: int = 18):
        super().__init__(parent)
        self.setObjectName("SubCard" if sub else "Card")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(padding, padding, padding, padding)
        self.lay.setSpacing(10)


class Badge(QLabel):
    def __init__(self, text: str = "", tone: str = "idle"):
        super().__init__(text)
        self.setObjectName("Badge")
        self.set(text, tone)

    def set(self, text: str, tone: str) -> None:
        self.setText(text)
        self.setProperty("tone", tone)
        self.style().unpolish(self)
        self.style().polish(self)


class Segmented(QFrame):
    """Pill-style exclusive choice."""
    changed = Signal(str)

    def __init__(self, options: Iterable[tuple[str, str]], value: str | None = None):
        super().__init__()
        self.setObjectName("Segmented")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        for key, text in options:
            b = QPushButton(text)
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.changed.emit(k))
            self.group.addButton(b)
            lay.addWidget(b)
            self._buttons[key] = b
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        if value is not None:
            self.set_value(value)

    def value(self) -> str | None:
        for k, b in self._buttons.items():
            if b.isChecked():
                return k
        return None

    def set_value(self, key: str) -> None:
        if key in self._buttons:
            self._buttons[key].setChecked(True)


def page_header(title: str, subtitle: str) -> QVBoxLayout:
    return vbox(label(title, "PageTitle"), label(subtitle, "PageSubtitle", wrap=True), spacing=2)


class ErrorDialog(QDialog):
    """Friendly message + collapsible technical details + copy button."""

    def __init__(self, parent: QWidget | None, title: str, message: str, details: str | None = None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        t = label(title, "SectionTitle")
        m = label(message, wrap=True, selectable=True)
        lay.addWidget(t)
        lay.addWidget(m)
        self._details = details or ""
        if details:
            box = QPlainTextEdit(details)
            box.setReadOnly(True)
            box.setMinimumHeight(180)
            box.setVisible(False)
            toggle = button("Show details", "ghost")
            toggle.clicked.connect(lambda: (box.setVisible(not box.isVisible()),
                                            toggle.setText("Hide details" if box.isVisible() else "Show details")))
            lay.addWidget(toggle, alignment=Qt.AlignmentFlag.AlignLeft)
            lay.addWidget(box)
        btns = QDialogButtonBox()
        copy = button("Copy details", icon_name="copy", on_click=self._copy)
        btns.addButton(copy, QDialogButtonBox.ButtonRole.ActionRole)
        ok = button("Close", "primary", on_click=self.accept)
        btns.addButton(ok, QDialogButtonBox.ButtonRole.AcceptRole)
        lay.addWidget(btns)

    def _copy(self) -> None:
        text = f"{self.windowTitle()}\n\n{self._details}".strip()
        QGuiApplication.clipboard().setText(text)


def show_error(parent: QWidget | None, title: str, message: str, details: str | None = None) -> None:
    ErrorDialog(parent, title, message, details).exec()
