"""Custom title bar: logo, app name, theme toggle, window buttons."""
from __future__ import annotations

import sys

from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QMouseEvent, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QToolButton, QWidget

from app import APP_NAME
from app.gui import icons
from app.gui.theme_manager import ThemeManager
from app.paths import asset

IS_WIN = sys.platform == "win32"


class TitleBar(QWidget):
    HEIGHT = 40

    def __init__(self, window):
        super().__init__()
        self.win = window
        self.setObjectName("TitleBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(self.HEIGHT)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 0, 0, 0)
        lay.setSpacing(8)

        self.logo = QLabel()
        pm = QPixmap(asset("icons/logo-48.png"))
        pm.setDevicePixelRatio(2.0)
        self.logo.setPixmap(pm)
        self.logo.setFixedSize(22, 22)
        self.logo.setScaledContents(True)
        self.name = QLabel(APP_NAME)
        self.name.setObjectName("AppName")
        self.sub = QLabel("local batch text-to-speech")
        self.sub.setObjectName("AppSub")
        lay.addWidget(self.logo)
        lay.addWidget(self.name)
        lay.addWidget(self.sub)
        lay.addStretch(1)

        self.theme_btn = self._btn("ThemeBtn", "Toggle dark / light mode", 32)
        self.theme_btn.clicked.connect(lambda: ThemeManager.instance().toggle())
        self.min_btn = self._btn("MinBtn", "Minimise")
        self.min_btn.clicked.connect(self.win.showMinimized)
        self.max_btn = self._btn("MaxBtn", "Maximise")
        self.max_btn.clicked.connect(self.win.toggle_maximized)
        self.close_btn = self._btn("CloseBtn", "Close")
        self.close_btn.clicked.connect(self.win.close)
        lay.addWidget(self.theme_btn)
        lay.addSpacing(6)
        for b in (self.min_btn, self.max_btn, self.close_btn):
            lay.addWidget(b)

        ThemeManager.instance().changed.connect(self.refresh_icons)
        self.refresh_icons()

    def _btn(self, obj: str, tip: str, width: int = 46) -> QToolButton:
        b = QToolButton()
        b.setObjectName(obj)
        b.setToolTip(tip)
        b.setFixedSize(width if obj != "ThemeBtn" else 32, self.HEIGHT if obj != "ThemeBtn" else 30)
        b.setIconSize(QSize(16, 16))
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return b

    def refresh_icons(self, *_):
        tm = ThemeManager.instance()
        t = tm.t
        self.theme_btn.setIcon(icons.icon("sun" if tm.mode == "dark" else "moon", t["text"], 16))
        self.theme_btn.setToolTip("Switch to light mode" if tm.mode == "dark" else "Switch to dark mode")
        self.min_btn.setIcon(icons.icon("minimize", t["text"], 14))
        self.update_max_icon()
        ic = icons.icon("close", t["text"], 14)
        ic.addPixmap(icons.pixmap("close", "#FFFFFF", 14), ic.Mode.Active)
        self.close_btn.setIcon(ic)

    def update_max_icon(self) -> None:
        t = ThemeManager.instance().t
        maxed = self.win.isMaximized()
        self.max_btn.setIcon(icons.icon("restore" if maxed else "maximize", t["text"], 14))
        self.max_btn.setToolTip("Restore" if maxed else "Maximise")

    def is_drag_area(self, p: QPoint) -> bool:
        child = self.childAt(p)
        return child is None or isinstance(child, QLabel)

    # Non-Windows fallback (Windows uses WM_NCHITTEST -> HTCAPTION).
    def mousePressEvent(self, e: QMouseEvent):
        if not IS_WIN and e.button() == Qt.MouseButton.LeftButton and self.is_drag_area(e.position().toPoint()):
            self.win.windowHandle().startSystemMove()
            return
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e: QMouseEvent):
        if not IS_WIN and self.is_drag_area(e.position().toPoint()):
            self.win.toggle_maximized()
            return
        super().mouseDoubleClickEvent(e)
