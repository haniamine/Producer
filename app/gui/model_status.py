"""Sidebar model state: a coloured dot, the state (Stopped / Loading model… / Ready / Generating…) and a
start / stop button. Collapsed sidebar: dot + button only, details in the tooltip."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMessageBox, QVBoxLayout, QWidget

from app.adapters import registry
from app.core.model_service import VARIANT_LABELS, ModelState
from app.gui.theme_manager import ThemeManager
from app.gui.widgets import IconButton, show_error

TOKEN = {"ready": "success", "busy": "accent", "loading": "warning", "starting": "warning", "idle": "muted",
         "stopped": "muted", "stopping": "warning", "error": "danger", "installing": "warning", "not_installed": "muted"}
PULSE = {"loading", "starting", "stopping", "busy", "installing"}


class ModelStatus(QFrame):
    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName("ModelStatus")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.collapsed = False
        self._pulse_on = True

        self.dot = QLabel()
        self.dot.setFixedSize(10, 10)
        self.title = QLabel("Model")
        self.title.setObjectName("ModelStatusTitle")
        self.state_lbl = QLabel()
        self.state_lbl.setObjectName("ModelStatusState")
        self.sub = QLabel()
        self.sub.setObjectName("ModelStatusSub")
        self.btn = IconButton("play", "", 15, "text", on_click=self._toggle)
        self.btn.setFixedSize(30, 30)

        # expanded: [dot] state / model name ............ [button]
        self.text_box = QWidget()
        tv = QVBoxLayout(self.text_box)
        tv.setContentsMargins(0, 0, 0, 0)
        tv.setSpacing(0)
        tv.addWidget(self.state_lbl)
        tv.addWidget(self.sub)
        self.row = QHBoxLayout()
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(8)
        self.row.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.row.addWidget(self.text_box, 1)
        self.row.addWidget(self.btn, 0, Qt.AlignmentFlag.AlignVCenter)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 6, 8)
        lay.setSpacing(2)
        lay.addWidget(self.title)
        lay.addLayout(self.row)

        self._pulse = QTimer(self)
        self._pulse.setInterval(550)
        self._pulse.timeout.connect(self._tick)
        ctx.models.changed.connect(self._render)
        ThemeManager.instance().changed.connect(lambda *_: self._render(ctx.models.state))
        self._render(ctx.models.state)

    # ------------------------------------------------------------------ view
    def set_collapsed(self, collapsed: bool) -> None:
        self.collapsed = collapsed
        self.title.setVisible(not collapsed)
        self.text_box.setVisible(not collapsed)
        m = self.layout()
        m.setContentsMargins(*((4, 8, 4, 8) if collapsed else (10, 8, 6, 8)))
        self.row.setSpacing(4 if collapsed else 8)
        self._render(self.ctx.models.state)

    def _subtitle(self, st: ModelState) -> str:
        if not st.model_id:
            return "Settings > Install"
        name = registry.get(st.model_id).display_name
        variants = sorted({VARIANT_LABELS.get(e.loaded_variant, e.loaded_variant)
                           for e in self.ctx.engines.engines(st.model_id) if e.running and e.loaded_variant})
        return ", ".join(variants) if variants and st.key in ("ready", "busy") else name

    def _render(self, st: ModelState) -> None:
        t = ThemeManager.instance().t
        color = t[TOKEN.get(st.key, "muted")]
        if st.key in PULSE and not self._pulse_on:
            color = t["surface3"]
        self.dot.setStyleSheet(f"background: {color}; border-radius: 5px;")
        self.state_lbl.setText(st.text)
        self.state_lbl.setStyleSheet(f"color: {t[TOKEN.get(st.key, 'muted')] if st.key == 'error' else t['text']};"
                                     " font-weight: 600; font-size: 12px;")
        sub = self._subtitle(st)
        self.sub.setText(self.sub.fontMetrics().elidedText(sub, Qt.TextElideMode.ElideRight, 120))
        if st.can_stop:
            self.btn.set_icon_name("stop")
            action = "Stop the model (frees the VRAM)"
        else:
            self.btn.set_icon_name("play")
            action = "Load the model now" if st.can_start else ""
        self.btn.setEnabled(st.can_start or st.can_stop)
        self.btn.setToolTip(action)
        tip = f"Model: {st.text}\n\n{st.detail}" + (f"\n\n{action}." if action else "")
        self.setToolTip(tip)
        if st.key in PULSE and not self._pulse.isActive():
            self._pulse.start()
        elif st.key not in PULSE and self._pulse.isActive():
            self._pulse.stop()
            self._pulse_on = True

    def _tick(self) -> None:
        self._pulse_on = not self._pulse_on
        self._render(self.ctx.models.state)

    # --------------------------------------------------------------- actions
    def _toggle(self) -> None:
        st = self.ctx.models.state
        if st.can_stop:
            if self.ctx.models.queue_has_work():
                if QMessageBox.question(
                        self.window(), "Stop the model",
                        "The queue still has items to generate.\n\nStopping pauses the queue: items being generated "
                        "go back to the queue. Click Resume in the Queue tab to continue later.\n\nStop the model?"
                ) != QMessageBox.StandardButton.Yes:
                    return
            from app.gui.busy_dialog import BusyDialog
            dlg = BusyDialog(self.window(), "Stopping the model",
                             f"Stopping {registry.get(st.model_id).display_name if st.model_id else 'the model'} "
                             "and freeing the VRAM…")
            dlg.open()
            self.ctx.models.stop(on_done=lambda: dlg.finish(message="Model stopped."))
        elif st.can_start:
            err = self.ctx.models.start()
            if err:
                show_error(self.window(), "Cannot load the model", err)
