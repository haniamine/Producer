"""Dark / light themes built from a small token palette, applied as one QSS."""
from __future__ import annotations

from string import Template

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication

PALETTES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#0F1117", "surface": "#171A23", "surface2": "#1E2230", "surface3": "#262B3B",
        "border": "#2A2F3E", "text": "#E7E9F0", "muted": "#8E95A8", "accent": "#7C5CFF",
        "accent_hover": "#9178FF", "accent_soft": "#2A2550", "on_accent": "#FFFFFF",
        "danger": "#F2615E", "danger_soft": "#3A1F25", "success": "#34C77B", "warning": "#F5A524",
        "titlebar": "#0B0D12", "sidebar": "#12141C", "selection": "#3A3170", "scroll": "#353B4E",
    },
    "light": {
        "bg": "#F3F4F8", "surface": "#FFFFFF", "surface2": "#F1F2F7", "surface3": "#E8EAF1",
        "border": "#DFE2EA", "text": "#1A1D27", "muted": "#626A7D", "accent": "#6A47FF",
        "accent_hover": "#5733F0", "accent_soft": "#ECE7FF", "on_accent": "#FFFFFF",
        "danger": "#D93B38", "danger_soft": "#FDE8E8", "success": "#1E9E5A", "warning": "#C27A00",
        "titlebar": "#E9EBF2", "sidebar": "#ECEEF4", "selection": "#D9D0FF", "scroll": "#C5CAD6",
    },
}

QSS = Template(r"""
* { font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif; font-size: 13px; color: $text; }
QMainWindow, #Root { background: $bg; }
#Content { background: $bg; }
QToolTip { background: $surface3; color: $text; border: 1px solid $border; padding: 4px 8px; border-radius: 6px; }

/* ---- title bar ---- */
#TitleBar { background: $titlebar; border-bottom: 1px solid $border; }
#TitleBar QLabel#AppName { font-weight: 600; font-size: 13px; }
#TitleBar QLabel#AppSub { color: $muted; font-size: 12px; }
#TitleBar QToolButton { background: transparent; border: none; border-radius: 0px; padding: 0px; }
#TitleBar QToolButton:hover { background: $surface3; }
#TitleBar QToolButton#CloseBtn:hover { background: #E81123; }
#TitleBar QToolButton#ThemeBtn { border-radius: 8px; }

/* ---- sidebar ---- */
#Sidebar { background: $sidebar; border-right: 1px solid $border; }
#Sidebar QToolButton { background: transparent; border: none; border-radius: 10px; padding: 9px 12px;
    text-align: left; color: $muted; font-size: 13px; font-weight: 500; }
#Sidebar QToolButton:hover { background: $surface2; color: $text; }
#Sidebar QToolButton:checked { background: $accent_soft; color: $accent; font-weight: 600; }
#Sidebar QToolButton#CollapseBtn { color: $muted; }
#Sidebar QLabel#SideFooter { color: $muted; font-size: 11px; }
#Sidebar QFrame#ModelStatus { background: $surface2; border: 1px solid $border; border-radius: 10px; }
#Sidebar QFrame#ModelStatus QToolButton { padding: 4px; border-radius: 8px; }
#Sidebar QFrame#ModelStatus QToolButton:hover { background: $surface3; }
#Sidebar QLabel#ModelStatusTitle { color: $muted; font-size: 10px; font-weight: 600; letter-spacing: 0.5px; }
#Sidebar QLabel#ModelStatusSub { color: $muted; font-size: 11px; }

/* ---- page chrome ---- */
QLabel#PageTitle { font-size: 22px; font-weight: 650; }
QLabel#PageSubtitle { color: $muted; font-size: 13px; }
QLabel#SectionTitle { font-size: 15px; font-weight: 600; }
QLabel#Muted, QLabel[muted="true"] { color: $muted; }
QLabel#Hint { color: $muted; font-size: 12px; }
QLabel#ErrorText { color: $danger; }
QLabel#Badge { border-radius: 9px; padding: 2px 9px; font-size: 11px; font-weight: 600; }
QLabel#Badge[tone="ok"] { background: rgba(52,199,123,0.16); color: $success; }
QLabel#Badge[tone="busy"] { background: $accent_soft; color: $accent; }
QLabel#Badge[tone="error"] { background: $danger_soft; color: $danger; }
QLabel#Badge[tone="idle"] { background: $surface3; color: $muted; }
QLabel#Badge[tone="warn"] { background: rgba(245,165,36,0.16); color: $warning; }

#Card { background: $surface; border: 1px solid $border; border-radius: 14px; }
#Card:hover { border-color: $surface3; }
#SubCard { background: $surface2; border: 1px solid $border; border-radius: 10px; }

/* ---- buttons ---- */
QPushButton { background: $surface2; border: 1px solid $border; border-radius: 9px; padding: 7px 14px; font-weight: 500; }
QPushButton:hover { background: $surface3; }
QPushButton:pressed { background: $border; }
QPushButton:disabled { color: $muted; background: $surface2; border-color: $border; }
QPushButton[kind="primary"] { background: $accent; color: $on_accent; border: 1px solid $accent; font-weight: 600; }
QPushButton[kind="primary"]:hover { background: $accent_hover; border-color: $accent_hover; }
QPushButton[kind="primary"]:disabled { background: $surface3; color: $muted; border-color: $surface3; }
QPushButton[kind="danger"] { color: $danger; }
QPushButton[kind="danger"]:hover { background: $danger_soft; border-color: $danger; }
QPushButton[kind="ghost"] { background: transparent; border: 1px solid transparent; }
QPushButton[kind="ghost"]:hover { background: $surface2; border-color: $border; }
QPushButton[kind="ghost"]:disabled, QPushButton[kind="danger"]:disabled { color: $muted; background: transparent;
    border-color: transparent; }
QPushButton:disabled { color: $muted; background: transparent; }
QToolButton { background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 4px; }
QToolButton:hover { background: $surface3; }
QToolButton:checked { background: $accent_soft; }
QToolButton:disabled { color: $muted; }

/* ---- inputs ---- */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background: $surface2; border: 1px solid $border; border-radius: 9px; padding: 6px 9px;
    selection-background-color: $selection; selection-color: $text; }
QPlainTextEdit, QTextEdit { padding: 8px; }
QLineEdit:hover, QPlainTextEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover { border-color: $surface3; }
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus { border-color: $accent; }
QLineEdit:disabled, QPlainTextEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled { color: $muted; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox::down-arrow { image: url($arrow); width: 10px; height: 10px; }
QComboBox QAbstractItemView { background: $surface; border: 1px solid $border; border-radius: 8px; padding: 4px;
    selection-background-color: $accent_soft; selection-color: $text; outline: none; }
QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button { width: 16px; border: none; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image: url($arrow_up); width: 8px; height: 8px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: url($arrow); width: 8px; height: 8px; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator, QTreeView::indicator, QListView::indicator { width: 16px; height: 16px; border-radius: 5px; border: 1px solid $border; background: $surface2; }
QCheckBox::indicator:hover, QListView::indicator:hover { border-color: $accent; }
QCheckBox::indicator:checked, QTreeView::indicator:checked, QListView::indicator:checked { background: $accent; border-color: $accent; image: url($check); }
QRadioButton::indicator { width: 14px; height: 14px; border-radius: 8px; border: 1px solid $border; background: $surface2; }
QRadioButton::indicator:checked { background: $accent; border: 4px solid $surface2; outline: 1px solid $accent; }

/* ---- segmented control ---- */
#Segmented { background: $surface2; border: 1px solid $border; border-radius: 10px; }
#Segmented QPushButton { background: transparent; border: none; border-radius: 8px; padding: 5px 12px; color: $muted; }
#Segmented QPushButton:hover { color: $text; }
#Segmented QPushButton:checked { background: $surface; color: $text; font-weight: 600; border: 1px solid $border; }

/* ---- progress ---- */
QProgressBar { background: $surface3; border: none; border-radius: 4px; height: 8px; text-align: center; color: transparent; }
QProgressBar::chunk { background: $accent; border-radius: 4px; }

/* ---- lists / trees / tables ---- */
QListWidget, QTreeWidget, QTableWidget, QTreeView { background: $surface; border: 1px solid $border; border-radius: 10px;
    outline: none; alternate-background-color: $surface2; }
QListWidget::item { padding: 6px 8px; border-radius: 7px; }
QListWidget::item:hover, QTreeWidget::item:hover { background: $surface2; }
QListWidget::item:selected, QTreeWidget::item:selected, QTableWidget::item:selected { background: $accent_soft; color: $text; }
QTreeWidget::item { padding: 5px 2px; }
QHeaderView::section { background: $surface2; color: $muted; border: none; border-bottom: 1px solid $border;
    padding: 6px 8px; font-weight: 600; font-size: 12px; }
QTableWidget { gridline-color: $border; }
QTableCornerButton::section { background: $surface2; border: none; }

/* ---- scrollbars ---- */
QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: $scroll; border-radius: 4px; min-height: 30px; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: $scroll; border-radius: 4px; min-width: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

QMenu { background: $surface; border: 1px solid $border; border-radius: 10px; padding: 5px; }
QMenu::item { padding: 6px 22px 6px 12px; border-radius: 6px; }
QMenu::item:selected { background: $accent_soft; }
QMenu::item:disabled { color: $muted; }
QMenu::separator { height: 1px; background: $border; margin: 4px 6px; }
QDialog { background: $bg; }
QMessageBox { background: $bg; }
QSplitter::handle { background: transparent; }
QGroupBox { border: 1px solid $border; border-radius: 10px; margin-top: 14px; padding: 10px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: $muted; }
""")


def system_is_dark() -> bool:
    hints = QGuiApplication.styleHints()
    try:
        return hints.colorScheme() == Qt.ColorScheme.Dark
    except AttributeError:  # very old Qt
        return QGuiApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128


def resolve_mode(setting: str) -> str:
    if setting in ("dark", "light"):
        return setting
    return "dark" if system_is_dark() else "light"


def tokens(mode: str) -> dict[str, str]:
    return PALETTES[mode]


def apply_theme(app: QApplication, mode: str) -> None:
    from app.gui.icons import icon_file  # local import: icons depend on QApplication

    t = dict(PALETTES[mode])
    t["arrow"] = icon_file("chevron_down", t["muted"])
    t["arrow_up"] = icon_file("chevron_up", t["muted"])
    t["check"] = icon_file("check", "#FFFFFF")
    app.setStyleSheet(QSS.substitute(t))

    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(t["bg"]))
    pal.setColor(QPalette.ColorRole.Base, QColor(t["surface2"]))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(t["surface2"]))
    pal.setColor(QPalette.ColorRole.Text, QColor(t["text"]))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(t["text"]))
    pal.setColor(QPalette.ColorRole.Button, QColor(t["surface2"]))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(t["text"]))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(t["accent"]))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(t["on_accent"]))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(t["muted"]))
    pal.setColor(QPalette.ColorRole.Link, QColor(t["accent"]))
    pal.setColor(QPalette.ColorRole.LinkVisited, QColor(t["accent"]))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(t["surface3"]))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(t["text"]))
    app.setPalette(pal)
