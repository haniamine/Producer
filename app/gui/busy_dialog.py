"""Modal "please wait" dialog with a progress bar.

Blocks every window of the app (not the event loop: engine signals keep arriving) until finish() is called.
It has no close button and ignores Escape. The bar moves toward 95 % over the expected time, then jumps to
100 % when the work is done, so a slow stop never looks frozen and a quick one never looks broken.
"""
from __future__ import annotations

import math
import time
from typing import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QKeyEvent
from PySide6.QtWidgets import QDialog, QProgressBar, QVBoxLayout, QWidget

from app.gui.widgets import label

TICK_MS = 40
MIN_SHOWN_MS = 450   # a stop that takes 50 ms still shows the dialog long enough to read it


class BusyDialog(QDialog):
    def __init__(self, parent: QWidget | None, title: str, message: str, expected_ms: int = 2500):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        # title bar without a close button: the dialog closes itself when the work is done
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.CustomizeWindowHint | Qt.WindowType.WindowTitleHint)
        self.setMinimumWidth(420)
        self._done = False
        self._started = time.monotonic()
        # value(t) = 950 * (1 - e^(-t/tau)): about 80 % at expected_ms, never reaches the end on its own
        self._step = 1 - math.exp(-TICK_MS / max(1.0, expected_ms / 1.6))

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 20)
        lay.setSpacing(10)
        self.title_lbl = label(title, "SectionTitle")
        self.msg_lbl = label(message, wrap=True)
        self.msg_lbl.setObjectName("Hint")
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        lay.addWidget(self.title_lbl)
        lay.addWidget(self.msg_lbl)
        lay.addSpacing(4)
        lay.addWidget(self.bar)

        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _tick(self) -> None:
        v = self.bar.value()
        self.bar.setValue(v + max(1, round((950 - v) * self._step)) if v < 950 else v)

    def finish(self, then: Callable[[], None] | None = None, message: str = "Done.") -> None:
        """The work is done: fill the bar, close (after MIN_SHOWN_MS at least), then call then()."""
        if self._done:
            return
        self._done = True
        self._timer.stop()
        self.bar.setValue(1000)
        self.msg_lbl.setText(message)
        shown = int((time.monotonic() - self._started) * 1000)

        def close() -> None:
            self.accept()
            if then:
                then()

        QTimer.singleShot(max(180, MIN_SHOWN_MS - shown), close)

    # no way to dismiss it by hand
    def closeEvent(self, e: QCloseEvent) -> None:
        if self._done:
            super().closeEvent(e)
        else:
            e.ignore()

    def keyPressEvent(self, e: QKeyEvent) -> None:
        if e.key() == Qt.Key.Key_Escape:
            e.ignore()
            return
        super().keyPressEvent(e)

    def reject(self) -> None:
        if self._done:
            super().reject()
