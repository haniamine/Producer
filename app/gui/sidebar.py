"""Collapsible navigation sidebar."""
from __future__ import annotations

from PySide6.QtCore import QPropertyAnimation, QSize, Qt, Signal, QEasingCurve
from PySide6.QtWidgets import QButtonGroup, QLabel, QToolButton, QVBoxLayout, QWidget

from app import APP_VERSION
from app.gui import icons
from app.gui.theme_manager import ThemeManager

EXPANDED, COLLAPSED = 200, 62


class Sidebar(QWidget):
    page_selected = Signal(int)
    collapsed_changed = Signal(bool)

    def __init__(self, entries: list[tuple[str, str]], collapsed: bool = False):
        super().__init__()
        self.setObjectName("Sidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.entries = entries
        self.collapsed = collapsed
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 14, 10, 12)
        lay.setSpacing(4)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: list[QToolButton] = []
        for i, (icon_name, text) in enumerate(entries):
            b = QToolButton()
            b.setCheckable(True)
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            b.setIconSize(QSize(19, 19))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setMinimumHeight(40)
            b.setSizePolicy(b.sizePolicy().horizontalPolicy().Expanding, b.sizePolicy().verticalPolicy())
            b.clicked.connect(lambda _=False, idx=i: self.page_selected.emit(idx))
            self.group.addButton(b, i)
            lay.addWidget(b)
            self.buttons.append(b)
        lay.addStretch(1)
        self._lay = lay
        self.status_widget = None
        self.footer = QLabel(f"v{APP_VERSION}")
        self.footer.setObjectName("SideFooter")
        self.footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.footer)
        self.collapse_btn = QToolButton()
        self.collapse_btn.setObjectName("CollapseBtn")
        self.collapse_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.collapse_btn.setIconSize(QSize(17, 17))
        self.collapse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.collapse_btn.setMinimumHeight(36)
        self.collapse_btn.clicked.connect(self.toggle)
        lay.addWidget(self.collapse_btn)

        self._anim = QPropertyAnimation(self, b"maximumWidth", self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim2 = QPropertyAnimation(self, b"minimumWidth", self)
        self._anim2.setDuration(160)
        self._anim2.setEasingCurve(QEasingCurve.Type.OutCubic)

        w = COLLAPSED if collapsed else EXPANDED
        self.setFixedWidth(w)
        ThemeManager.instance().changed.connect(self.refresh)
        self.refresh()

    def set_status_widget(self, w) -> None:
        """A widget shown above the version footer (the model state); told when the sidebar collapses."""
        self.status_widget = w
        self._lay.insertWidget(self._lay.indexOf(self.footer), w)
        self._lay.insertSpacing(self._lay.indexOf(self.footer), 6)
        w.set_collapsed(self.collapsed)

    def set_current(self, idx: int) -> None:
        self.buttons[idx].setChecked(True)

    def set_badge(self, idx: int, text: str) -> None:
        icon_name, label = self.entries[idx]
        self.entries[idx] = (icon_name, label.split("  ")[0] + (f"  {text}" if text else ""))
        self.refresh()

    def toggle(self) -> None:
        self.collapsed = not self.collapsed
        start, end = (EXPANDED, COLLAPSED) if self.collapsed else (COLLAPSED, EXPANDED)
        for a in (self._anim, self._anim2):
            a.stop()
            a.setStartValue(start)
            a.setEndValue(end)
            a.start()
        self.refresh()
        self.collapsed_changed.emit(self.collapsed)

    def refresh(self, *_):
        t = ThemeManager.instance().t
        for b, (icon_name, text) in zip(self.buttons, self.entries):
            b.setIcon(icons.icon(icon_name, t["muted"], 19, active_color=t["accent"]))
            b.setText("" if self.collapsed else f"  {text}")
            b.setToolTip(text.split("  ")[0] if self.collapsed else "")
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly if self.collapsed
                                 else Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.collapse_btn.setIcon(icons.icon("chevron_right" if self.collapsed else "chevron_left", t["muted"], 17))
        self.collapse_btn.setText("" if self.collapsed else "  Collapse")
        self.collapse_btn.setToolTip("Expand sidebar" if self.collapsed else "Collapse sidebar")
        self.collapse_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly if self.collapsed
                                             else Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.footer.setVisible(not self.collapsed)
        if self.status_widget is not None:
            self.status_widget.set_collapsed(self.collapsed)
