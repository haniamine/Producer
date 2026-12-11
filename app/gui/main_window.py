"""Main window: custom title bar + sidebar + stacked pages."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QSettings, Qt
from PySide6.QtGui import QCloseEvent, QIcon
from PySide6.QtWidgets import QHBoxLayout, QStackedWidget, QVBoxLayout, QWidget

from app import APP_NAME
from app.gui.frameless import FramelessWindow
from app.gui.sidebar import Sidebar
from app.gui.titlebar import TitleBar
from app.paths import asset


class MainWindow(FramelessWindow):
    def __init__(self, ctx, pages: list[tuple[str, str, QWidget]]):
        super().__init__()
        self.ctx = ctx
        self._closed = False         # close started (pages stop navigating)
        self._shutdown_done = False  # services closed: the window may really close
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(asset("logo.ico")))
        self.setMinimumSize(980, 640)

        root = QWidget()
        root.setObjectName("Root")
        v = QVBoxLayout(root)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        self.title_bar = TitleBar(self)
        self.set_title_bar(self.title_bar)
        v.addWidget(self.title_bar)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.sidebar = Sidebar([(ic, text) for ic, text, _ in pages],
                               collapsed=bool(ctx.settings.get("sidebar_collapsed")))
        self.sidebar.collapsed_changed.connect(lambda c: ctx.settings.set("sidebar_collapsed", c))
        self.stack = QStackedWidget()
        self.stack.setObjectName("Content")
        for _, _, w in pages:
            self.stack.addWidget(w)
        self.sidebar.page_selected.connect(self.go_to)
        body.addWidget(self.sidebar)
        body.addWidget(self.stack, 1)
        v.addLayout(body, 1)
        self.setCentralWidget(root)

        self._qs = QSettings("TTSStudio", "TTSStudio")
        geo = self._qs.value("geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        else:
            self.resize(1280, 820)
        self.go_to(0)

    def go_to(self, idx: int) -> None:
        if self._closed:  # a deferred navigation (e.g. after "Add to queue") can fire after close
            return
        self.stack.setCurrentIndex(idx)
        self.sidebar.set_current(idx)
        w = self.stack.widget(idx)
        if hasattr(w, "on_shown"):
            w.on_shown()

    def page(self, cls):
        for i in range(self.stack.count()):
            if isinstance(self.stack.widget(i), cls):
                return i, self.stack.widget(i)
        raise KeyError(cls)

    def changeEvent(self, e):
        if e.type() == QEvent.Type.WindowStateChange:
            self.title_bar.update_max_icon()
        super().changeEvent(e)

    def closeEvent(self, e: QCloseEvent):
        if self._shutdown_done:
            super().closeEvent(e)
            return
        if self._closed:  # already closing: waiting for the engine to stop
            e.ignore()
            return
        self._closed = True
        self._qs.setValue("geometry", self.saveGeometry())
        for i in range(self.stack.count()):  # page drafts go to the DB before it closes
            w = self.stack.widget(i)
            if hasattr(w, "save_state"):
                w.save_state()
        ctx = self.ctx
        if hasattr(ctx, "engines_running") and ctx.engines_running():
            # stopping the engine can take a few seconds: keep the window responsive behind a progress dialog
            from app.gui.busy_dialog import BusyDialog
            e.ignore()
            dlg = BusyDialog(self, f"Closing {APP_NAME}", "Stopping the model and freeing the VRAM…")
            dlg.open()

            def close_now() -> None:
                self._shutdown_done = True
                self.close()

            ctx.shutdown_async(lambda: dlg.finish(close_now, "Model stopped. Closing…"))
            return
        if hasattr(ctx, "shutdown"):
            ctx.shutdown()
        self._shutdown_done = True
        super().closeEvent(e)
