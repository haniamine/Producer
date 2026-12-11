"""Settings tab: model installation cards + general preferences."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout, QLineEdit, QMessageBox,
    QPlainTextEdit, QProgressBar, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from app.adapters import registry
from app.adapters.base import ModelAdapter
from app.gui.widgets import Badge, Card, Segmented, button, hbox, label, page_header, show_error, vbox

STATUS_UI = {
    "not_installed": ("Not installed", "idle"),
    "installing": ("Installing", "busy"),
    "installed": ("Installed", "ok"),
    "error": ("Error", "error"),
}


def gb(n: float) -> str:
    return f"{n / 1e9:.1f} GB"


class ModelCard(Card):
    def __init__(self, ctx, adapter: ModelAdapter, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.a = adapter
        svc = ctx.installs

        self.badge = Badge()
        lic = label(f'<a href="{adapter.license_url}" style="text-decoration:none">{adapter.license}</a>', "Hint")
        lic.setOpenExternalLinks(True)
        repo = label(f'<a href="{adapter.homepage}" style="text-decoration:none">Official repo ↗</a>', "Hint")
        repo.setOpenExternalLinks(True)
        self.lay.addLayout(hbox(label(adapter.display_name, "SectionTitle"), self.badge, None, lic, 10, repo))
        self.lay.addWidget(label(adapter.description, "Muted", wrap=True))

        facts = QFormLayout()
        facts.setHorizontalSpacing(18)
        facts.setVerticalSpacing(4)
        self.disk_lbl = label("", selectable=True)
        self.vram_lbl = label(adapter.vram_note)
        self.engine_lbl = label(adapter.engine_note)
        self.where_lbl = label("", "Hint", wrap=True, selectable=True)
        self.runtime_lbl = label("", "Hint", wrap=True, selectable=True)
        facts.addRow(label("Disk", "Muted"), self.disk_lbl)
        facts.addRow(label("VRAM", "Muted"), self.vram_lbl)
        facts.addRow(label("Engine", "Muted"), self.engine_lbl)
        facts.addRow(label("Location", "Muted"), self.where_lbl)
        facts.addRow(label("Runtime", "Muted"), self.runtime_lbl)
        self.lay.addLayout(facts)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setFixedHeight(8)
        self.step_lbl = label("", "Hint")
        self.lay.addWidget(self.step_lbl)
        self.lay.addWidget(self.progress)

        self.error_lbl = label("", "ErrorText", wrap=True, selectable=True)
        self.details_btn = button("Details", "ghost", "info", on_click=self._show_details)
        self.lay.addLayout(hbox(self.error_lbl, self.details_btn, stretch_at=0))

        self.install_btn = button("Install", "primary", "download", on_click=lambda: svc.install(adapter.id))
        self.cancel_btn = button("Cancel install", "danger", "cancel", on_click=self._cancel)
        self.verify_btn = button("Verify / repair", icon_name="shield", on_click=self._verify)
        self.test_btn = button("Test voice", icon_name="play", on_click=self._test)
        self.uninstall_btn = button("Uninstall", "danger", "trash", on_click=self._uninstall)
        self.log_btn = button("Show log", "ghost", "file", on_click=self._toggle_log)
        self.lay.addLayout(hbox(self.install_btn, self.cancel_btn, self.verify_btn, self.test_btn, None,
                                self.log_btn, self.uninstall_btn))
        self.test_lbl = label("", "Hint", wrap=True, selectable=True)
        self.lay.addWidget(self.test_lbl)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumBlockCount(3000)
        self.log_box.setMinimumHeight(220)
        self.log_box.setVisible(False)
        self.log_box.setStyleSheet("font-family: Consolas, 'Cascadia Mono', monospace; font-size: 12px;")
        self.lay.addWidget(self.log_box)

        svc.log_line.connect(self._on_log)
        svc.progress.connect(self._on_progress)
        svc.state_changed.connect(lambda m: m == adapter.id and self.refresh())
        svc.operation_failed.connect(self._on_failed)
        ctx.settings.changed.connect(lambda k, _v: k == "models_dir" and self.refresh())
        self.refresh()

    # ------------------------------------------------------------------ view
    def refresh(self) -> None:
        svc = self.ctx.installs
        st = svc.status(self.a.id)
        busy = svc.is_busy(self.a.id)
        status = "installing" if busy else st["status"]
        text, tone = STATUS_UI.get(status, ("?", "idle"))
        if status == "error" and any(w in (st.get("error") or "") for w in ("interrupted", "cancelled")):
            text, tone = "Incomplete", "warn"
        self.badge.set(text, tone)
        extra = st.get("extra") or {}
        disk = f"{gb(self.a.weights_size_bytes())} weights (3 checkpoints)"
        if extra.get("engine_bytes"):
            disk += f" + {gb(extra['engine_bytes'])} engine environment (measured)"
        else:
            disk += " + engine environment (PyTorch CUDA, measured after install)"
        self.disk_lbl.setText(disk)
        models_dir = extra.get("models_dir") or str(self.ctx.settings.models_dir)
        self.where_lbl.setText(f"Engine: {self.a.engine_dir()}\nWeights: {models_dir}")
        rt = extra.get("runtime") or {}
        if rt.get("ok"):
            gpu = f"{rt.get('gpu')} ({rt.get('vram_total_gb')} GB)" if rt.get("cuda_available") else "CUDA not available"
            pk = rt.get("packages") or {}
            self.runtime_lbl.setText(f"Python {rt.get('python')} · torch {rt.get('torch')} · qwen-tts {pk.get('qwen-tts')} · {gpu}")
        else:
            self.runtime_lbl.setText("-")
        self.progress.setVisible(busy)
        self.step_lbl.setVisible(busy)
        if busy:
            frac, lbl = svc.last_progress.get(self.a.id, (0.0, ""))
            self._on_progress(self.a.id, frac, lbl)
        err = st.get("error") if status == "error" else None
        self.error_lbl.setText(err or "")
        self.error_lbl.setVisible(bool(err))
        self.details_btn.setVisible(bool(err and st.get("details")))

        installed = status == "installed"
        self.install_btn.setVisible(not busy and not installed)
        self.install_btn.setText("Resume install" if status == "error" and not installed else "Install")
        self.cancel_btn.setVisible(busy)
        self.verify_btn.setVisible(not busy and status in ("installed", "error"))
        self.verify_btn.setText("Verify / repair")
        self.test_btn.setVisible(installed and not busy)
        self.uninstall_btn.setVisible(not busy and (installed or status == "error" or self.a.engine_dir().exists()))
        self.test_btn.setEnabled(not getattr(self, "_testing", False))

    def _toggle_log(self) -> None:
        vis = not self.log_box.isVisible()
        self.log_box.setVisible(vis)
        if vis and not self.log_box.toPlainText():
            self.log_box.setPlainText("\n".join(self.ctx.installs.logs.get(self.a.id, [])))
        self.log_btn.setText("Hide log" if vis else "Show log")

    def _on_log(self, model_id: str, line: str) -> None:
        if model_id != self.a.id:
            return
        if self.ctx.installs.is_busy(model_id) and not self.log_box.isVisible():
            self._toggle_log()
        self.log_box.appendPlainText(line)

    def _on_progress(self, model_id: str, frac: float, lbl: str) -> None:
        if model_id != self.a.id:
            return
        self.progress.setValue(int(frac * 1000))
        self.step_lbl.setText(f"{lbl}  ·  {frac * 100:.0f}%")

    def _on_failed(self, model_id: str, code: str, msg: str, details: str) -> None:
        if model_id == self.a.id:
            from app.engines.common.protocol import FRIENDLY, UNKNOWN
            show_error(self, FRIENDLY.get(code, FRIENDLY[UNKNOWN])[0], msg, details)

    def _show_details(self) -> None:
        st = self.ctx.installs.status(self.a.id)
        show_error(self, f"{self.a.display_name}: error", st.get("error") or "", st.get("details"))

    # --------------------------------------------------------------- actions
    def _cancel(self) -> None:
        if QMessageBox.question(self, "Cancel install", "Stop the installation? Finished downloads are kept "
                                "and the install can be resumed later.") == QMessageBox.StandardButton.Yes:
            self.ctx.installs.cancel(self.a.id)

    def _verify(self) -> None:
        st = self.ctx.installs.status(self.a.id)
        if st["status"] == "error":
            # repair = run the (idempotent, resumable) full install again
            self.ctx.installs.install(self.a.id)
        else:
            self.ctx.installs.verify(self.a.id)
        self.log_box.clear()

    def _uninstall(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("Uninstall")
        box.setText(f"Uninstall {self.a.display_name}?\n\nThis deletes its engine environment:\n{self.a.engine_dir()}")
        cb = QCheckBox(f"Also delete the downloaded weights ({gb(self.a.weights_size_bytes())})")
        box.setCheckBox(cb)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        ok, err = self.ctx.installs.uninstall(self.a.id, cb.isChecked())
        if not ok:
            show_error(self, "Uninstall incomplete", "Some files could not be deleted.", err)

    def _test(self) -> None:
        self._testing = True
        self.test_btn.setEnabled(False)
        self.test_lbl.setText("Generating a test sample... (the first run loads the model, ~10-60 s)")

        def done(ok: bool, info: dict):
            self._testing = False
            self.test_btn.setEnabled(True)
            if ok:
                self.test_lbl.setText(
                    f"✓ {info['duration']:.1f} s of audio in {info['gen_seconds']:.1f} s"
                    f"{' (+ ' + format(info['load_seconds'], '.1f') + ' s model load)' if info.get('load_seconds') else ''}"
                    f" · peak VRAM {info.get('vram_peak_gb', 0):.2f} GB · {info['output_path']}")
                self.ctx.player.play(info["output_path"])
            else:
                self.test_lbl.setText("✗ " + info.get("message", "failed"))
                show_error(self, info.get("title", "Test failed"), info.get("message", ""), info.get("details"))

        self.ctx.test_voice(self.a.id, done)


class SettingsPage(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        s = ctx.settings
        content = QWidget()
        col = QVBoxLayout(content)
        col.setContentsMargins(28, 24, 28, 28)
        col.setSpacing(14)
        col.addLayout(page_header("Settings", "Install local TTS models and set your preferences. "
                                              "Everything stays on this machine."))
        col.addSpacing(4)
        col.addWidget(label("Models", "SectionTitle"))
        self.cards = [ModelCard(ctx, a) for a in registry.all_adapters()]
        for c in self.cards:
            col.addWidget(c)

        col.addSpacing(6)
        col.addWidget(label("Preferences", "SectionTitle"))
        prefs = Card()
        form = QFormLayout()
        form.setHorizontalSpacing(24)
        form.setVerticalSpacing(12)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        self.theme = Segmented([("dark", "Dark"), ("light", "Light"), ("system", "Follow system")], s.get("theme"))
        self.theme.changed.connect(lambda v: s.set("theme", v))
        s.changed.connect(lambda k, v: k == "theme" and self.theme.set_value(v))
        form.addRow("Theme", self.theme)

        form.addRow("Output folder", self._folder_row("output_dir"))
        self.pattern = QLineEdit(s.get("naming_pattern"))
        self.pattern.setPlaceholderText("{index:03}_{voice}_{text}")
        self.pattern.editingFinished.connect(lambda: s.set("naming_pattern", self.pattern.text().strip() or
                                                           "{index:03}_{voice}_{text}"))
        pat_box = QVBoxLayout()
        pat_box.setSpacing(3)
        pat_box.addWidget(self.pattern)
        pat_box.addWidget(label("Tokens: {index} {line} {voice} {text} {job} {date} {time} {filename} "
                                "(csv column). Python format specs work, e.g. {index:03}.", "Hint", wrap=True))
        form.addRow("File naming", pat_box)

        self.fmt = QComboBox()
        self.fmt.addItem("WAV (16-bit PCM)", "wav")
        self.fmt.addItem("FLAC (lossless, smaller)", "flac")
        self._select(self.fmt, s.get("output_format"))
        self.fmt.currentIndexChanged.connect(lambda: s.set("output_format", self.fmt.currentData()))
        self.sr = QComboBox()
        self.sr.addItem("Native - 24 kHz (model output)", "native")
        self.sr.addItem("48 kHz (resampled from 24 kHz, no extra detail)", "48000")
        self._select(self.sr, s.get("sample_rate"))
        self.sr.currentIndexChanged.connect(lambda: s.set("sample_rate", self.sr.currentData()))
        form.addRow("Output format", hbox(self.fmt, self.sr, None))

        form.addRow("Models folder", self._folder_row("models_dir", hint="Changing it does not move existing "
                                                      "downloads: re-run Install / repair or move the folders yourself."))
        self.device = QComboBox()
        self.device.addItem("CUDA (NVIDIA GPU)", "cuda")
        self.device.addItem("CPU (very slow)", "cpu")
        self._select(self.device, s.get("device"))
        self.device.currentIndexChanged.connect(lambda: s.set("device", self.device.currentData()))
        self.dtype = QComboBox()
        self.dtype.addItem("bfloat16 (recommended on RTX 30xx+)", "bfloat16")
        self.dtype.addItem("float16", "float16")
        self.dtype.addItem("float32 (CPU / debugging)", "float32")
        self._select(self.dtype, s.get("dtype"))
        self.dtype.currentIndexChanged.connect(lambda: s.set("dtype", self.dtype.currentData()))
        form.addRow("Device / precision", hbox(self.device, self.dtype, None))

        self.preload = QCheckBox("Preload the model when the app starts")
        self.preload.setChecked(bool(s.get("preload_model")))
        self.preload.toggled.connect(lambda v: s.set("preload_model", bool(v)))
        pre_box = QVBoxLayout()
        pre_box.setSpacing(3)
        pre_box.addWidget(self.preload)
        pre_box.addWidget(label("Loads the model in the background right after the app opens, so the first "
                                "generation starts at once (the checkpoint used last; preset voices by default). "
                                "Uses about 4 GB of VRAM while the app is open. Without it, the first generation "
                                "loads the model. Start / stop it any time from the Model box at the bottom of "
                                "the sidebar.", "Hint", wrap=True))
        form.addRow("Model loading", pre_box)

        self.conc = QSpinBox()
        self.conc.setRange(1, 4)
        self.conc.setValue(int(s.get("max_concurrent")))
        self.conc.valueChanged.connect(lambda v: s.set("max_concurrent", v))
        form.addRow("Max concurrent jobs", hbox(self.conc, label(
            "Each extra job runs its own engine process with its own copy of the model in VRAM. "
            "Keep 1 on a 12 GB GPU.", "Hint", wrap=True), stretch_at=1))
        self.batch = QSpinBox()
        self.batch.setRange(1, 16)
        self.batch.setValue(int(s.get("batch_size")))
        self.batch.valueChanged.connect(lambda v: s.set("batch_size", v))
        form.addRow("Batch size", hbox(self.batch, label(
            "Lines generated together in one pass (same job and voice type). Measured on an RTX 3060: "
            "1 → 23 s of audio/min, 4 → 68 s/min, 8 → 109 s/min. Higher uses more VRAM (auto-reduced if it runs "
            "out). A seed reproduces a file exactly only with the same batch.", "Hint", wrap=True), stretch_at=1))
        prefs.lay.addLayout(form)

        logs = button("Open log folder", "ghost", "folder",
                      on_click=lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(ctx.log_dir))))
        prefs.lay.addLayout(hbox(None, logs))
        col.addWidget(prefs)

        col.addSpacing(6)
        col.addWidget(label("Audio clean-up", "SectionTitle"))
        col.addWidget(self._cleanup_card())
        col.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

    def _cleanup_card(self) -> Card:
        """Options applied automatically to every generated file (engines/common/audio_post.py)."""
        s = self.ctx.settings
        card = Card()
        card.lay.addWidget(label("Applied automatically to every file the queue generates. Changes apply to the "
                                 "next files generated.", "Hint", wrap=True))
        form = QFormLayout()
        form.setHorizontalSpacing(24)
        form.setVerticalSpacing(12)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        def check(key: str, text: str) -> QCheckBox:
            cb = QCheckBox(text)
            cb.setChecked(bool(s.get(key)))
            cb.toggled.connect(lambda v: s.set(key, bool(v)))
            return cb

        self.clean_end = check("post_clean_end", "Clean endings")
        self.silence = QSpinBox()
        self.silence.setRange(0, 2000)
        self.silence.setSingleStep(50)
        self.silence.setSuffix(" ms")
        self.silence.setValue(int(s.get("post_silence_ms")))
        self.silence.valueChanged.connect(lambda v: s.set("post_silence_ms", int(v)))
        self.silence.setEnabled(self.clean_end.isChecked())
        self.clean_end.toggled.connect(self.silence.setEnabled)
        end_box = QVBoxLayout()
        end_box.setSpacing(3)
        end_box.addLayout(hbox(self.clean_end, 16, label("Silence after"), self.silence, None))
        end_box.addWidget(label("Ends each text with punctuation if it has none (the model then finishes the last "
                                "word better), softens the last 25 ms so the file never stops on a click, and adds "
                                "silence after it.", "Hint", wrap=True))
        form.addRow("Endings", end_box)

        self.normalize = check("post_normalize", "Match loudness")
        self.target = QDoubleSpinBox()
        self.target.setRange(-30.0, -10.0)
        self.target.setSingleStep(1.0)
        self.target.setDecimals(1)
        self.target.setSuffix(" LUFS")
        self.target.setValue(float(s.get("post_target_lufs")))
        self.target.valueChanged.connect(lambda v: s.set("post_target_lufs", float(v)))
        self.target.setEnabled(self.normalize.isChecked())
        self.normalize.toggled.connect(self.target.setEnabled)
        loud_box = QVBoxLayout()
        loud_box.setSpacing(3)
        loud_box.addLayout(hbox(self.normalize, 16, label("Target"), self.target, None))
        loud_box.addWidget(label("Brings every file to the same loudness (EBU R128 / LUFS), so one sentence is not "
                                 "louder than the next. Peaks are kept under -1 dBFS. -20 LUFS leaves room for "
                                 "music; set the final video loudness in the edit.", "Hint", wrap=True))
        form.addRow("Loudness", loud_box)

        self.check_cb = check("post_check", "Check tone and endings")
        chk_box = QVBoxLayout()
        chk_box.setSpacing(3)
        chk_box.addWidget(self.check_cb)
        chk_box.addWidget(label("Measures each file and marks with ⚠ in the Queue those worth listening to: a "
                                "cut-off last word, a tone higher or lower than the rest of the job, or a sentence "
                                "that starts much higher than the previous one ends. Adds about 1 s per file.",
                                "Hint", wrap=True))
        form.addRow("Check", chk_box)
        card.lay.addLayout(form)
        return card

    @staticmethod
    def _select(combo: QComboBox, value) -> None:
        i = combo.findData(value)
        if i >= 0:
            combo.setCurrentIndex(i)

    def _folder_row(self, key: str, hint: str | None = None):
        s = self.ctx.settings
        edit = QLineEdit(s.get(key))
        edit.editingFinished.connect(lambda: edit.text().strip() and s.set(key, os.path.normpath(edit.text().strip())))

        def browse():
            d = QFileDialog.getExistingDirectory(self, "Choose folder", edit.text() or str(Path.home()))
            if d:
                edit.setText(os.path.normpath(d))
                s.set(key, os.path.normpath(d))

        def open_dir():
            p = Path(edit.text())
            p.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(edit, 1)
        row.addWidget(button("Browse…", on_click=browse))
        row.addWidget(button("", "ghost", "folder", on_click=open_dir, tooltip="Open folder"))
        if hint:
            box = QVBoxLayout()
            box.setSpacing(3)
            box.addLayout(row)
            box.addWidget(label(hint, "Hint", wrap=True))
            return box
        return row
