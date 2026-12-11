"""Create tab: build a batch job (lines x voices) from a form generated from the adapter's schema."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout,
    QHeaderView, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QScrollArea,
    QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.adapters import registry
from app.adapters.base import ModelAdapter, VoiceOption
from app.core import jobs
from app.gui.params_form import ParamsCard
from app.gui.voice_dialogs import VoiceCloneDialog, VoiceDesignDialog

DRAFT_KEY = "draft:create"  # the form, saved in the settings table so it survives a restart
from app.gui.widgets import Badge, Card, IconButton, Segmented, button, hbox, label, page_header, show_error

KIND_TITLES = {"preset": "Preset voices", "design": "Designed voices", "clone": "Cloned voices"}


class VoiceRow(QWidget):
    toggled = Signal()

    def __init__(self, opt: VoiceOption, on_play, on_delete=None):
        super().__init__()
        self.opt = opt
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 2, 4, 2)
        lay.setSpacing(6)
        self.check = QCheckBox(opt.label)
        self.check.setToolTip(opt.description or opt.label)
        self.check.toggled.connect(lambda _c: self.toggled.emit())
        lay.addWidget(self.check, 1)
        if not opt.supports_instruction:
            tag = label("no tone", "Hint")
            tag.setToolTip("This voice type does not support tone / emotion instructions.")
            lay.addWidget(tag)
        self.play = IconButton("play", "Preview this voice", 14, "muted", on_click=lambda: on_play(self))
        lay.addWidget(self.play)
        if on_delete:
            lay.addWidget(IconButton("trash", "Delete this custom voice", 14, "muted", on_click=lambda: on_delete(opt)))

    def set_busy(self, busy: bool) -> None:
        self.play.setEnabled(not busy)
        self.play.setToolTip("Generating preview…" if busy else "Preview this voice")


class CreatePage(QWidget):
    open_queue = Signal()

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.adapter: ModelAdapter | None = None
        self.voice_rows: list[VoiceRow] = []
        self.editing_job: int | None = None
        self._presets_loading = False
        self._pending_voices: set[str] = set()   # restored selection, applied once the voices are listed
        self._restoring = False
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(600)
        self._save_timer.timeout.connect(self.save_state)

        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(28, 24, 28, 28)
        root.setSpacing(14)
        root.addLayout(page_header("Create", "Each line (or paragraph) becomes one audio file, "
                                             "generated with every selected voice."))

        self.edit_banner = Card(sub=True, padding=12)
        self.edit_lbl = label("", wrap=True)
        self.edit_banner.lay.addLayout(hbox(Badge("Editing", "warn"), self.edit_lbl,
                                            button("Cancel edit", "ghost", "close", on_click=self.cancel_edit),
                                            stretch_at=1))
        self.edit_banner.setVisible(False)
        root.addWidget(self.edit_banner)

        self.empty = Card()
        self.empty.lay.addWidget(label("No model installed yet", "SectionTitle"))
        self.empty.lay.addWidget(label("Install a text-to-speech model from the Settings tab to start creating audio.",
                                       "Muted", wrap=True))
        self.go_settings = button("Open Settings", "primary", "settings")
        self.empty.lay.addLayout(hbox(self.go_settings, None))
        root.addWidget(self.empty)

        self.body = QWidget()
        cols = QHBoxLayout(self.body)
        cols.setContentsMargins(0, 0, 0, 0)
        cols.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(14)
        right = QVBoxLayout()
        right.setSpacing(14)
        cols.addLayout(left, 3)
        cols.addLayout(right, 2)
        root.addWidget(self.body)
        root.addStretch(1)

        # ---------------- text card
        tcard = Card()
        self.mode = Segmented([("simple", "Text"), ("table", "Table (per-line options)")], "simple")
        self.mode.changed.connect(self._switch_mode)
        self.split = Segmented([("line", "1 line = 1 file"), ("paragraph", "1 paragraph = 1 file")],
                               ctx.settings.get("split_mode"))
        self.split.changed.connect(lambda v: (ctx.settings.set("split_mode", v), self._update_count()))
        imp = button("Import .txt / .csv", icon_name="import", on_click=self._import)
        tcard.lay.addLayout(hbox(label("Text", "SectionTitle"), None, imp))
        tcard.lay.addLayout(hbox(self.mode, None, self.split))
        self.text = QPlainTextEdit()
        self.text.setPlaceholderText("Type or paste text here.\nEach line becomes one audio file.\n\n"
                                     "Tip: switch to Table to set a voice, a tone instruction or a file name per line.")
        self.text.setMinimumHeight(260)
        self.text.textChanged.connect(self._update_count)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Text", "Voice (optional)", "Instruction (optional)", "File name (optional)"])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c in (1, 2, 3):
            hh.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(1, 120)
        self.table.setColumnWidth(2, 170)
        self.table.setColumnWidth(3, 130)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setMinimumHeight(260)
        self.table.setAlternatingRowColors(True)
        self.table.itemChanged.connect(lambda _i: self._update_count())
        tbl_wrap = QWidget()
        tl = QVBoxLayout(tbl_wrap)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.addWidget(self.table)
        tl.addLayout(hbox(button("Add row", "ghost", "plus", on_click=self._add_row),
                          button("Remove selected", "ghost", "trash", on_click=self._remove_rows), None,
                          label("Voice: a voice name from the list (blank = all selected voices).", "Hint")))
        self.text_stack = QStackedWidget()
        self.text_stack.addWidget(self.text)
        self.text_stack.addWidget(tbl_wrap)
        tcard.lay.addWidget(self.text_stack)
        self.count_lbl = label("", "Hint")
        tcard.lay.addWidget(self.count_lbl)
        left.addWidget(tcard)

        # ---------------- instruction card
        self.icard = Card()
        self.icard.lay.addWidget(label("Tone / emotion", "SectionTitle"))
        self.instruction = QLineEdit()
        self.instruction.setPlaceholderText('e.g. "Speak slowly, solemn and grave."')
        self.instruction.textChanged.connect(self._schedule_save)
        self.icard.lay.addWidget(self.instruction)
        self.icard.lay.addWidget(label("Applies to every line unless a line has its own instruction (Table mode). "
                                       "Speed is also controlled here (e.g. \"speak fast\"): the model has no speed "
                                       "parameter. Ignored by cloned voices.", "Hint", wrap=True))
        left.addWidget(self.icard)

        # ---------------- params card
        self.pcard = ParamsCard()
        self.pcard.changed.connect(self._schedule_save)
        left.addWidget(self.pcard)
        left.addStretch(1)

        # ---------------- model card
        mcard = Card()
        mcard.lay.addWidget(label("Model", "SectionTitle"))
        self.model_combo = QComboBox()
        self.model_combo.currentIndexChanged.connect(self._on_model_changed)
        mcard.lay.addWidget(self.model_combo)
        self.model_caps = label("", "Hint", wrap=True)
        mcard.lay.addWidget(self.model_caps)
        right.addWidget(mcard)

        # ---------------- voices card
        vcard = Card()
        self.refresh_voices_btn = IconButton("refresh", "Reload voices from the model", 15, "muted",
                                             on_click=lambda: self._load_presets(force=True))
        vcard.lay.addLayout(hbox(label("Voices", "SectionTitle"), None, self.refresh_voices_btn))
        self.voice_list = QListWidget()
        self.voice_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.voice_list.setMinimumHeight(300)
        vcard.lay.addWidget(self.voice_list)
        self.voice_status = label("", "Hint", wrap=True)
        vcard.lay.addWidget(self.voice_status)
        self.design_btn = button("Design a voice", icon_name="sparkle", on_click=self._design_voice)
        self.clone_btn = button("Clone a voice", icon_name="mic", on_click=self._clone_voice)
        vcard.lay.addLayout(hbox(self.design_btn, self.clone_btn, None))
        right.addWidget(vcard)

        # ---------------- output card
        ocard = Card()
        ocard.lay.addWidget(label("Output", "SectionTitle"))
        of = QFormLayout()
        of.setHorizontalSpacing(14)
        of.setVerticalSpacing(8)
        self.job_name = QLineEdit()
        self.job_name.textChanged.connect(self._update_count)
        self.subfolder = QLineEdit()
        self.subfolder.setPlaceholderText("(defaults to the job name)")
        self.subfolder.textChanged.connect(self._update_count)
        of.addRow("Job name", self.job_name)
        of.addRow("Subfolder", self.subfolder)
        ocard.lay.addLayout(of)
        self.files_lbl = label("", wrap=True)
        self.files_lbl.setObjectName("SectionTitle")
        self.dest_lbl = label("", "Hint", wrap=True, selectable=True)
        ocard.lay.addWidget(self.files_lbl)
        ocard.lay.addWidget(self.dest_lbl)
        self.add_btn = button("Add to queue", "primary", "plus", on_click=self._submit)
        self.add_btn.setMinimumHeight(40)
        ocard.lay.addWidget(self.add_btn)
        self.added_lbl = label("", "Hint", wrap=True)
        ocard.lay.addWidget(self.added_lbl)
        right.addWidget(ocard)
        right.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        ctx.installs.state_changed.connect(lambda _m: self.refresh_models())
        ctx.settings.changed.connect(lambda k, _v: k in ("output_dir", "naming_pattern", "output_format")
                                     and self._update_count())
        self._new_job_name()
        self.refresh_models()
        self.restore_state()

    # ================================================================ draft (survives restarts)
    def _schedule_save(self, *_a) -> None:
        if not self._restoring:
            self._save_timer.start()

    def draft(self) -> dict[str, Any]:
        table = self.text_stack.currentIndex() == 1
        rows = []
        if table:  # keep rows exactly as typed (including empty text cells)
            for r in range(self.table.rowCount()):
                rows.append({"text": self._cell(r, 0), "voice": self._cell(r, 1), "instruction": self._cell(r, 2),
                             "filename": self._cell(r, 3)})
        return {
            "model_id": self.model_combo.currentData(),
            "mode": "table" if table else "simple",
            "split": self.split.value() or "line",
            "text": self.text.toPlainText(),
            "rows": rows,
            "voices": sorted(set(self.selected_voice_keys()) | self._pending_voices),
            "instruction": self.instruction.text(),
            "params": self._params() if self.adapter else {},
            "advanced": self.pcard.advanced_visible(),
            "job_name": self.job_name.text(),
            "subfolder": self.subfolder.text(),
            "editing_job": self.editing_job,
        }

    def save_state(self) -> None:
        self._save_timer.stop()
        try:
            self.ctx.db.set_setting(DRAFT_KEY, self.draft())
        except Exception:  # never lose the app over a draft (e.g. DB already closed)
            import logging
            logging.getLogger(__name__).warning("could not save the Create draft", exc_info=True)

    def restore_state(self) -> None:
        d = self.ctx.db.get_setting(DRAFT_KEY)
        if not isinstance(d, dict):
            return
        self._restoring = True
        try:
            mid = d.get("model_id")
            if mid and self.model_combo.findData(mid) >= 0 and mid != self.model_combo.currentData():
                self.model_combo.setCurrentIndex(self.model_combo.findData(mid))
            self._apply_spec(d)
            if d.get("job_name"):
                self.job_name.setText(d["job_name"])
            self.pcard.toggle_advanced(bool(d.get("advanced")))
            job_id = d.get("editing_job")
            job = self.ctx.db.get_job(job_id) if isinstance(job_id, int) else None
            if job:
                self._show_edit_banner(job)
        finally:
            self._restoring = False
        self._update_count()

    # ================================================================ models
    def on_shown(self) -> None:
        self.refresh_models()

    def refresh_models(self) -> None:
        installed = [a for a in registry.all_adapters() if a.id in self.ctx.installs.installed_ids()]
        current = self.model_combo.currentData()
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        for a in installed:
            self.model_combo.addItem(a.display_name, a.id)
        if current:
            i = self.model_combo.findData(current)
            if i >= 0:
                self.model_combo.setCurrentIndex(i)
        self.model_combo.blockSignals(False)
        self.empty.setVisible(not installed)
        self.body.setVisible(bool(installed))
        if installed and (self.adapter is None or self.adapter.id != self.model_combo.currentData()):
            self._on_model_changed()

    def _on_model_changed(self) -> None:
        mid = self.model_combo.currentData()
        if not mid:
            return
        self.adapter = registry.get(mid)
        caps = self.adapter.capabilities
        parts = [n for f, n in ((caps.preset_voices, "preset voices"), (caps.voice_design, "voice design"),
                                (caps.voice_cloning, "voice cloning"), (caps.instruction, "tone instructions")) if f]
        self.model_caps.setText(f"{self.adapter.short_description}\nSupports: {', '.join(parts)}.")
        self.icard.setVisible(caps.instruction)
        self.design_btn.setVisible(caps.voice_design)
        self.clone_btn.setVisible(caps.voice_cloning)
        self._build_params()
        self._load_presets()

    # ================================================================ params
    def _build_params(self, values: dict | None = None) -> None:
        assert self.adapter
        langs = (self.ctx.cached_presets(self.adapter.id) or {}).get("languages")
        self.pcard.build(self.adapter, langs, values)

    def _params(self) -> dict[str, Any]:
        return self.pcard.values()

    def _set_params(self, values: dict) -> None:
        self.pcard.set_values(values)

    # ================================================================ voices
    def _load_presets(self, force: bool = False) -> None:
        assert self.adapter
        cached = self.ctx.cached_presets(self.adapter.id)
        if cached and not force:
            self._fill_voices(cached)
            return
        if self._presets_loading:
            return
        self._presets_loading = True
        self.voice_status.setText("Reading voices from the model…")
        self._fill_voices(cached or {"speakers": []})
        mid = self.adapter.id

        def done(ok: bool, data: dict):
            self._presets_loading = False
            if self.adapter is None or self.adapter.id != mid:
                return
            if ok:
                self.voice_status.setText("")
                self._fill_voices(data)
                self._build_params(self._params())
            else:
                self.voice_status.setText("Could not read voices: " + data.get("message", ""))

        self.ctx.fetch_presets(mid, done)

    def voice_options(self) -> list[VoiceOption]:
        assert self.adapter
        return self.ctx.voice_options(self.adapter)

    def _fill_voices(self, _data: dict | None = None) -> None:
        checked = set(self.selected_voice_keys())
        if self._pending_voices:
            available = {o.key for o in self.voice_options()}
            checked |= self._pending_voices & available
            self._pending_voices -= available
        self.voice_list.clear()
        self.voice_rows = []
        last_kind = None
        for opt in self.voice_options():
            if opt.kind != last_kind:
                last_kind = opt.kind
                head = QListWidgetItem(KIND_TITLES[opt.kind].upper())
                head.setFlags(Qt.ItemFlag.NoItemFlags)
                f = head.font()
                f.setPointSizeF(8)
                f.setBold(True)
                head.setFont(f)
                self.voice_list.addItem(head)
            item = QListWidgetItem()
            row = VoiceRow(opt, self._preview_voice, self._delete_voice if opt.kind != "preset" else None)
            row.check.setChecked(opt.key in checked)
            row.toggled.connect(self._update_count)
            item.setSizeHint(row.sizeHint())
            self.voice_list.addItem(item)
            self.voice_list.setItemWidget(item, row)
            self.voice_rows.append(row)
        if not self.voice_rows:
            self.voice_status.setText(self.voice_status.text() or "No voices yet.")
        self._update_count()

    def selected_voice_keys(self) -> list[str]:
        return [r.opt.key for r in self.voice_rows if r.check.isChecked()]

    def set_selected_voices(self, keys: list[str]) -> None:
        listed = {r.opt.key for r in self.voice_rows}
        self._pending_voices = set(keys) - listed  # not listed yet (voices still loading): applied later
        for r in self.voice_rows:
            r.check.setChecked(r.opt.key in keys)

    def _preview_voice(self, row: VoiceRow) -> None:
        assert self.adapter
        opt = row.opt
        kind, _, ref = opt.key.partition(":")
        if kind in ("design", "clone"):
            v = self.ctx.db.get_voice(int(ref))
            if v and v.ref_audio and Path(v.ref_audio).exists():
                self.ctx.player.play(v.ref_audio)
            else:
                self.voice_status.setText("No sample saved for this voice.")
            return
        out = self.ctx.preview_path(self.adapter.id, f"preset-{ref}")
        if out.exists():
            self.ctx.player.play(str(out))
            return
        row.set_busy(True)
        self.voice_status.setText(f"Generating a preview of {opt.label}… (first run loads the model)")

        def done(ok: bool, info: dict):
            row.set_busy(False)
            if ok:
                self.voice_status.setText("")
                self.ctx.player.play(info["output_path"])
            else:
                self.voice_status.setText("Preview failed: " + info.get("message", "").split("\n")[0])

        self.ctx.generate_sample(self.adapter.id, text=f"Hello, I'm {opt.label}. This is a preview of my voice.",
                                 voice_key=opt.key, output=out, done=done)

    def _design_voice(self) -> None:
        if self.adapter and VoiceDesignDialog(self.ctx, self.adapter.id, self).exec():
            self._fill_voices()

    def _clone_voice(self) -> None:
        if self.adapter and VoiceCloneDialog(self.ctx, self.adapter.id, self).exec():
            self._fill_voices()

    def _delete_voice(self, opt: VoiceOption) -> None:
        if QMessageBox.question(self, "Delete voice", f"Delete the custom voice '{opt.label}'?\n"
                                "Queued items that use it will fail.") != QMessageBox.StandardButton.Yes:
            return
        self.ctx.db.delete_voice(int(opt.key.split(":")[1]))
        self._fill_voices()

    # ================================================================== text
    def _switch_mode(self, mode: str) -> None:
        if mode == "table" and self.text_stack.currentIndex() == 0:
            lines = jobs.split_text(self.text.toPlainText(), self.split.value() or "line")
            self.table.blockSignals(True)
            self.table.setRowCount(0)
            for ln in lines:
                self._add_row(ln)
            self.table.blockSignals(False)
            self.text_stack.setCurrentIndex(1)
        elif mode == "simple" and self.text_stack.currentIndex() == 1:
            rows = self._table_rows()
            if any(r.voice or r.instruction or r.filename for r in rows):
                if QMessageBox.question(self, "Switch to text", "Per-line voice / instruction / file name will be "
                                        "lost. Continue?") != QMessageBox.StandardButton.Yes:
                    self.mode.set_value("table")
                    return
            self.text.setPlainText("\n".join(r.text for r in rows))
            self.split.set_value("line")
            self.text_stack.setCurrentIndex(0)
        self.split.setVisible(mode == "simple")
        self._update_count()

    def _add_row(self, text: str = "", voice: str = "", instruction: str = "", filename: str = "") -> None:
        if not isinstance(text, str):
            text = ""
        r = self.table.rowCount()
        self.table.insertRow(r)
        for c, v in enumerate((text, voice, instruction, filename)):
            self.table.setItem(r, c, QTableWidgetItem(v))

    def _remove_rows(self) -> None:
        for r in sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True):
            self.table.removeRow(r)
        self._update_count()

    def _cell(self, r: int, c: int) -> str:
        it = self.table.item(r, c)
        return it.text().strip() if it else ""

    def _table_rows(self) -> list[jobs.Row]:
        rows = []
        for r in range(self.table.rowCount()):
            t = self._cell(r, 0)
            if t:
                rows.append(jobs.Row(t, self._cell(r, 1), self._cell(r, 2), self._cell(r, 3), line_no=len(rows) + 1))
        return rows

    def _rows(self) -> list[jobs.Row]:
        if self.text_stack.currentIndex() == 1:
            return self._table_rows()
        return [jobs.Row(t, line_no=i) for i, t in enumerate(jobs.split_text(self.text.toPlainText(),
                                                                             self.split.value() or "line"), 1)]

    def _resolve_voice(self, value: str, opts: list[VoiceOption]) -> str:
        """Map a table/CSV voice cell (key, label or preset id, case-insensitive) to a voice key."""
        if not value:
            return ""
        v = value.strip().lower()
        for o in opts:
            if v in (o.key.lower(), o.label.lower(), o.key.split(":", 1)[1].lower()):
                return o.key
        return value  # unknown: reported by the planner

    def _import(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "Import text", "", "Text or CSV (*.txt *.csv *.tsv);;All files (*)")
        if f:
            self.import_file(Path(f))

    def import_file(self, path: Path) -> None:
        content = jobs.read_text_file(path)
        if path.suffix.lower() in (".csv", ".tsv"):
            recs, errors = jobs.parse_csv(content)
            if not recs:
                show_error(self, "Import failed", "\n".join(errors) or "No rows found.")
                return
            self.table.blockSignals(True)
            self.table.setRowCount(0)
            for rec in recs:
                self._add_row(rec.get("text", ""), rec.get("voice", ""), rec.get("instruction", ""), rec.get("filename", ""))
            self.table.blockSignals(False)
            self.mode.set_value("table")
            self.text_stack.setCurrentIndex(1)
            self.split.setVisible(False)
            self.added_lbl.setText(f"Imported {len(recs)} rows from {path.name}" + (f" ({'; '.join(errors)})" if errors else ""))
        else:
            self.mode.set_value("simple")
            self._switch_mode("simple")
            self.text.setPlainText(content)
            self.added_lbl.setText(f"Imported {path.name}")
        if not self.job_name.text().strip() or self.job_name.text().startswith("Batch "):
            self.job_name.setText(path.stem)
        self._update_count()

    # ================================================================ output
    def _new_job_name(self) -> None:
        self.job_name.setText(time.strftime("Batch %Y-%m-%d %H.%M"))

    def _output_dir(self) -> Path:
        sub = self.subfolder.text().strip() or jobs.slug(self.job_name.text().strip() or "batch", 60)
        return self.ctx.settings.output_dir / jobs.safe_filename(sub, 80)

    def _plan(self) -> jobs.Plan:
        opts = self.voice_options()
        labels = {o.key: o.label for o in opts}
        rows = self._rows()
        for r in rows:
            r.voice = self._resolve_voice(r.voice, opts)
        selected = [(k, labels[k]) for k in self.selected_voice_keys() if k in labels]
        return jobs.plan_items(rows, selected, pattern=self.ctx.settings.get("naming_pattern"),
                               job_name=self.job_name.text().strip() or "batch",
                               ext=self.ctx.settings.get("output_format"), voice_labels=labels)

    def _update_count(self) -> None:
        if not hasattr(self, "files_lbl"):
            return
        self._schedule_save()
        if self.adapter is None:
            return
        rows = self._rows()
        nv = len(self.selected_voice_keys())
        self.count_lbl.setText(f"{len(rows)} {'line' if len(rows) == 1 else 'lines'}")
        plan = self._plan()
        n = len(plan.items)
        explicit = sum(1 for r in rows if r.voice)
        detail = f"{len(rows) - explicit} lines × {nv} voices" + (f" + {explicit} with their own voice" if explicit else "")
        self.files_lbl.setText(f"{n} {'file' if n == 1 else 'files'} will be produced")
        self.dest_lbl.setText(f"{detail}\n→ {self._output_dir()}"
                              + (f"\nFirst file: {plan.items[0].filename}" if plan.items else ""))
        self.add_btn.setEnabled(n > 0)
        self.add_btn.setText(("Save & re-queue" if self.editing_job else "Add to queue") + (f"  ({n})" if n else ""))

    def form_spec(self) -> dict[str, Any]:
        assert self.adapter
        return {
            "model_id": self.adapter.id,
            "mode": "table" if self.text_stack.currentIndex() == 1 else "simple",
            "split": self.split.value() or "line",
            "text": self.text.toPlainText(),
            "rows": [r.__dict__ for r in self._table_rows()] if self.text_stack.currentIndex() == 1 else [],
            "voices": self.selected_voice_keys(),
            "instruction": self.instruction.text().strip() if self.adapter.capabilities.instruction else "",
            "params": self._params(),
            "job_name": self.job_name.text().strip(),
            "subfolder": self.subfolder.text().strip(),
            "format": self.ctx.settings.get("output_format"),
            "sample_rate": self.ctx.settings.get("sample_rate"),
            "pattern": self.ctx.settings.get("naming_pattern"),
        }

    def _submit(self) -> None:
        if self.adapter is None:
            return
        plan = self._plan()
        if plan.errors:
            show_error(self, "Cannot add this job", "\n".join(plan.errors[:20]))
            return
        spec = self.form_spec()
        name = spec["job_name"] or "Batch"
        items = [it.__dict__ for it in plan.items]
        out = str(self._output_dir())
        if self.editing_job:
            self.ctx.queue.replace_job(self.editing_job, name, spec, out, items)
            self.added_lbl.setText(f"Saved “{name}” and re-queued {len(items)} files.")
            self.cancel_edit(keep_form=True)
        else:
            self.ctx.queue.add_job(name, self.adapter.id, spec, out, items)
            self.added_lbl.setText(f"Added “{name}” to the queue: {len(items)} files.")
            self._new_job_name()
        QTimer.singleShot(400, self.open_queue.emit)

    # ================================================================== edit
    def load_job(self, job) -> None:
        spec = job.spec
        i = self.model_combo.findData(job.model_id)
        if i < 0:
            show_error(self, "Cannot edit", f"The model of this job ({job.model_id}) is not installed.")
            return
        self.model_combo.setCurrentIndex(i)
        self._on_model_changed()
        self._apply_spec(spec)
        self.job_name.setText(job.name)
        self._show_edit_banner(job)
        self._update_count()

    def _show_edit_banner(self, job) -> None:
        self.editing_job = job.id
        self.edit_lbl.setText(f"Editing job “{job.name}”. Saving replaces its items and re-queues it "
                              "(already generated files are overwritten when regenerated).")
        self.edit_banner.setVisible(True)

    def _apply_spec(self, spec: dict) -> None:
        """Fill the form from a job spec or a saved draft (model already selected)."""
        if spec.get("mode") == "table":
            self.table.blockSignals(True)
            self.table.setRowCount(0)
            for r in spec.get("rows", []):
                self._add_row(r.get("text", ""), r.get("voice", ""), r.get("instruction", ""), r.get("filename", ""))
            self.table.blockSignals(False)
            self.mode.set_value("table")
            self.text_stack.setCurrentIndex(1)
            self.split.setVisible(False)
        else:
            self.mode.set_value("simple")
            self.text_stack.setCurrentIndex(0)
            self.split.setVisible(True)
            self.split.set_value(spec.get("split", "line"))
            self.text.setPlainText(spec.get("text", ""))
        self.set_selected_voices(list(spec.get("voices", [])))
        self.instruction.setText(spec.get("instruction", ""))
        self._set_params(spec.get("params", {}))
        self.subfolder.setText(spec.get("subfolder", ""))

    def cancel_edit(self, keep_form: bool = False) -> None:
        self.editing_job = None
        self.edit_banner.setVisible(False)
        if not keep_form:
            self._new_job_name()
        self._update_count()
