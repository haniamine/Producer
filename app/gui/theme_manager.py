"""Owns the current theme mode; widgets connect to `changed` to refresh icons."""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from app.core.settings import Settings
from app.gui import theme


class ThemeManager(QObject):
    changed = Signal(str)  # resolved mode: dark | light

    _instance: "ThemeManager | None" = None

    def __init__(self, app: QApplication, settings: Settings):
        super().__init__()
        self.app = app
        self.settings = settings
        self.mode = theme.resolve_mode(settings.get("theme"))
        ThemeManager._instance = self
        settings.changed.connect(self._on_setting)
        try:
            QGuiApplication.styleHints().colorSchemeChanged.connect(lambda *_: self.refresh())
        except AttributeError:
            pass

    @classmethod
    def instance(cls) -> "ThemeManager":
        assert cls._instance is not None
        return cls._instance

    @property
    def t(self) -> dict[str, str]:
        return theme.tokens(self.mode)

    def apply(self) -> None:
        theme.apply_theme(self.app, self.mode)
        self.changed.emit(self.mode)

    def refresh(self) -> None:
        mode = theme.resolve_mode(self.settings.get("theme"))
        if mode != self.mode:
            self.mode = mode
            self.apply()

    def toggle(self) -> None:
        """Title-bar toggle: flips to the explicit opposite mode."""
        self.settings.set("theme", "light" if self.mode == "dark" else "dark")

    def _on_setting(self, key: str, _value) -> None:
        if key == "theme":
            self.refresh()


def tok(name: str) -> str:
    return ThemeManager.instance().t[name]
