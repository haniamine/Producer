"""JSON batch tab: paste/open a JSON list of lines, review it as a list, queue some or all of it.

Each item becomes one file named XXX_SYY_<first 10>__<last 10>.<ext> in its own output folder
(see app/core/json_batch.py for the format). Items are grouped into one queue job per batch name
and folder. The whole tab (JSON, selection, model, tone, parameters, queued items) is saved in the
settings table and restored on the next start.
"""
from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from typing import Any

from PySide6.QtCore import QItemSelectionModel, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QBrush, QColor, QDesktopServices, QFont, QGuiApplication, QKeySequence, QShortcut, QTextCursor,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QHeaderView, QLineEdit, QMenu, QMessageBox, QPlainTextEdit,
    QScrollArea, QTableWidget, QTableWidgetItem, QHBoxLayout, QVBoxLayout, QWidget,
)

from app.adapters import registry
from app.adapters.base import ModelAdapter, VoiceOption
from app.core import json_batch
from app.gui.item_edit_dialog import ItemEditDialog
from app.gui.params_form import ParamsCard
from app.gui.theme_manager import ThemeManager
from app.gui.widgets import Card, IconButton, button, hbox, label, page_header, show_error

log = logging.getLogger(__name__)

DRAFT_KEY = "draft:json_batch"
COLS = ["", "#", "Scene", "Text", "Voice", "Batch", "File", "Status"]
C_CHECK, C_IDX, C_SCENE, C_TEXT, C_VOICE, C_BATCH, C_FILE, C_STATUS = range(8)
STATUS_TOKEN = {"done": "success", "failed": "danger", "running": "accent", "cancelled": "muted",
                "queued": "text", "error": "danger", "exists": "warning", "ready": "muted"}
PLACEHOLDER = """[
  {
    "text": "One critic called Dune: Part Three an unforgettable masterpiece.",
    "voice": "Ryan",
    "output": "E:/Studio/Film/videos/dune3/audio",
    "batch": "dune3",
    "scene": 1,
    "instruction": "Intimate and intriguing, slightly slower."
  }
]

Fields: text (required), voice, output (folder), batch, scene, instruction, index, seed.
File name: XXX_SYY_<first 10 chars>__<last 10 chars>.wav"""


class JsonBatchPage(QWidget):
    open_queue = Signal()

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.adapter: ModelAdapter | None = None
        self.entries: list[json_batch.Entry] = []
        self.planned: list[json_batch.Planned] = []
        self.checked: set[int] = set()             # entry indices (XXX) ticked in the list
        # entry index (XXX) -> settings changed with Edit in the list (never written to the JSON):
        # text, voice (key), instruction, params (only those differing from the Parameters card), seed
        self.overrides: dict[int, dict[str, Any]] = {}
        self.queued: dict[str, int] = {}           # output path (lower case) -> queue item id
        self.json_file = ""
        self._shown_json = None                    # JSON text the list was built from
        self._pending_voice = ""
        self._presets_loading = False
        self._restoring = False
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(800)
        self._save_timer.timeout.connect(self.save_state)

        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(28, 24, 28, 28)
        root.setSpacing(14)
        root.addLayout(page_header("JSON batch", "Paste or open a JSON list. Each item becomes one audio file "
                                                 "named XXX_SYY_<first 10 chars>__<last 10 chars> in its output folder."))

        self.empty = Card()
        self.empty.lay.addWidget(label("No model installed yet", "SectionTitle"))
        self.empty.lay.addWidget(label("Install a text-to-speech model from the Settings tab to queue audio.",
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

        # ---------------- JSON card
        jcard = Card()
        jcard.lay.addLayout(hbox(label("JSON", "SectionTitle"), None,
                                 button("Open .json", icon_name="import", on_click=self._open_file)))
        self.json_edit = QPlainTextEdit()
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.json_edit.setFont(mono)
        self.json_edit.setPlaceholderText(PLACEHOLDER)
        self.json_edit.setMinimumHeight(230)
        self.json_edit.textChanged.connect(self._on_json_edited)
        jcard.lay.addWidget(self.json_edit)
        self.show_btn = button("Show list", "primary", "queue", on_click=lambda: self.show_list())
        self.json_status = label("", "Hint", wrap=True)
        jcard.lay.addLayout(hbox(self.show_btn, self.json_status, stretch_at=1))
        left.addWidget(jcard)

        # ---------------- items card
        icard = Card()
        self.items_title = label("Items", "SectionTitle")
        icard.lay.addLayout(hbox(self.items_title, None,
                                 button("All", "ghost", on_click=lambda: self._select("all")),
                                 button("None", "ghost", on_click=lambda: self._select("none")),
                                 button("Not generated", "ghost", on_click=lambda: self._select("todo"),
                                        tooltip="Tick every item that has not been generated yet"),
                                 button("Clear list", "ghost", on_click=lambda: self._clear_list(),
                                        tooltip="Remove every item (empties the JSON). Ctrl+Z in the JSON undoes it")))
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        hh = self.table.horizontalHeader()
        for c in range(len(COLS)):
            hh.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(C_TEXT, QHeaderView.ResizeMode.Stretch)
        for c, w in ((C_CHECK, 30), (C_IDX, 46), (C_SCENE, 54), (C_VOICE, 100), (C_BATCH, 90), (C_FILE, 220),
                     (C_STATUS, 130)):
            self.table.setColumnWidth(c, w)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(340)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.cellDoubleClicked.connect(lambda r, _c: self._play_row(r))
        for keys, fn in ((QKeySequence.StandardKey.Delete, lambda: self._delete_rows(self._target_rows())),
                         ("Ctrl+Up", lambda: self._move_rows(self._target_rows(), "up")),
                         ("Ctrl+Down", lambda: self._move_rows(self._target_rows(), "down"))):
            sc = QShortcut(QKeySequence(keys), self.table)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)
        icard.lay.addWidget(self.table)
        self.queue_sel_btn = button("Queue selected", "primary", "plus", on_click=lambda: self._queue_selected())
        self.queue_all_btn = button("Queue all", icon_name="plus", on_click=lambda: self._queue_all())
        self.open_queue_btn = button("Open queue", "ghost", "queue", on_click=lambda: self.open_queue.emit())
        icard.lay.addLayout(hbox(self.queue_sel_btn, self.queue_all_btn, None, self.open_queue_btn))
        self.result_lbl = label("", "Hint", wrap=True)
        icard.lay.addWidget(self.result_lbl)
        left.addWidget(icard)
        left.addStretch(1)

        # ---------------- model card
        mcard = Card()
        mcard.lay.addWidget(label("Model", "SectionTitle"))
        self.model_combo = QComboBox()
        self.model_combo.currentIndexChanged.connect(self._on_model_changed)
        mcard.lay.addWidget(self.model_combo)
        self.model_caps = label("", "Hint", wrap=True)
        mcard.lay.addWidget(self.model_caps)
        self.voice_combo = QComboBox()
        self.voice_combo.currentIndexChanged.connect(self._on_default_voice)
        self.refresh_voices_btn = IconButton("refresh", "Reload voices from the model", 15, "muted",
                                             on_click=lambda: self._load_presets(force=True))
        mcard.lay.addWidget(label("Default voice (items without a \"voice\")", "Muted"))
        mcard.lay.addLayout(hbox(self.voice_combo, self.refresh_voices_btn, stretch_at=0))
        self.voices_hint = label("", "Hint", wrap=True, selectable=True)
        mcard.lay.addWidget(self.voices_hint)
        right.addWidget(mcard)

        # ---------------- tone card
        self.tcard = Card()
        self.tcard.lay.addWidget(label("Tone / emotion", "SectionTitle"))
        self.instruction = QLineEdit()
        self.instruction.setPlaceholderText('e.g. "Calm, low, suspenseful storytelling. Medium-slow pace."')
        self.instruction.textChanged.connect(self._schedule_save)
        self.tcard.lay.addWidget(self.instruction)
        self.tcard.lay.addWidget(label("Applies to every item unless the item has its own \"instruction\". "
                                       "Speed is asked for here too. Ignored by cloned voices.", "Hint", wrap=True))
        right.addWidget(self.tcard)

        # ---------------- params card
        self.pcard = ParamsCard()
        self.pcard.changed.connect(self._schedule_save)
        right.addWidget(self.pcard)

        # ---------------- output card
        ocard = Card()
        ocard.lay.addWidget(label("Output", "SectionTitle"))
        self.base_dir = QLineEdit()
        self.base_dir.setPlaceholderText(str(ctx.settings.output_dir))
        self.base_dir.editingFinished.connect(self._replan)
        ocard.lay.addLayout(hbox(label("Base folder"), self.base_dir,
                                 IconButton("folder", "Choose the base folder", 15, "muted", on_click=self._browse),
                                 stretch_at=1))
        ocard.lay.addWidget(label("Absolute \"output\" folders are used as they are. Relative ones are inside the "
                                  "base folder; an item without \"output\" goes to <base folder>\\<batch>. Opening a "
                                  ".json file sets the base folder to the file's folder.", "Hint", wrap=True))
        self.files_lbl = label("", "Hint", wrap=True, selectable=True)
        ocard.lay.addWidget(self.files_lbl)
        right.addWidget(ocard)
        right.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        ctx.installs.state_changed.connect(lambda _m: self.refresh_models())
        ctx.settings.changed.connect(lambda k, _v: k in ("output_dir", "output_format") and self._replan())
        ctx.queue.item_changed.connect(self._on_queue_item)
        ctx.queue.jobs_changed.connect(self._refresh_statuses)
        ThemeManager.instance().changed.connect(self._refresh_statuses)
        self.refresh_models()
        self.restore_state()
        self._update_buttons()

    # ================================================================ draft
    def _schedule_save(self, *_a) -> None:
        if not self._restoring:
            self._save_timer.start()

    def draft(self) -> dict[str, Any]:
        return {
            "json": self.json_edit.toPlainText(),
            "json_file": self.json_file,
            "shown": self._shown_json is not None,
            "shown_json": self._shown_json if self._shown_json != self.json_edit.toPlainText() else None,
            "base_dir": self.base_dir.text().strip(),
            "model_id": self.model_combo.currentData(),
            "default_voice": self.voice_combo.currentData() or self._pending_voice,
            "instruction": self.instruction.text(),
            "params": self.pcard.values() if self.adapter else {},
            "advanced": self.pcard.advanced_visible(),
            "checked": sorted(self.checked),
            "overrides": {str(k): v for k, v in self.overrides.items()},
            "queued": self.queued,
        }

    def save_state(self) -> None:
        self._save_timer.stop()
        try:
            self.ctx.db.set_setting(DRAFT_KEY, self.draft())
        except Exception:
            log.warning("could not save the JSON batch draft", exc_info=True)

    def restore_state(self) -> None:
        d = self.ctx.db.get_setting(DRAFT_KEY)
        if not isinstance(d, dict):
            return
        self._restoring = True
        try:
            mid = d.get("model_id")
            if mid and self.model_combo.findData(mid) >= 0 and mid != self.model_combo.currentData():
                self.model_combo.setCurrentIndex(self.model_combo.findData(mid))
            self.json_file = d.get("json_file") or ""
            self.base_dir.setText(d.get("base_dir") or "")
            self._set_default_voice(d.get("default_voice") or "")
            self.instruction.setText(d.get("instruction") or "")
            self.pcard.set_values(d.get("params") or {})
            self.pcard.toggle_advanced(bool(d.get("advanced")))
            self.queued = {str(k): int(v) for k, v in (d.get("queued") or {}).items()}
            self.checked = {int(i) for i in d.get("checked") or []}
            self.overrides = {int(k): v for k, v in (d.get("overrides") or {}).items() if isinstance(v, dict)}
            text = d.get("json") or ""
            shown_from = d.get("shown_json")
            if d.get("shown"):
                # rebuild the list the user was looking at (it may predate later edits of the JSON)
                self.json_edit.setPlainText(shown_from if shown_from is not None else text)
                self.show_list(keep_checked=True)
            self.json_edit.setPlainText(text)
        finally:
            self._restoring = False
        self._on_json_edited()

    # ================================================================ models / voices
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
        elif self.adapter is not None:
            self._fill_voices()  # voices may have been designed / cloned in the Create tab meanwhile

    def _on_model_changed(self) -> None:
        mid = self.model_combo.currentData()
        if not mid:
            return
        values = self.pcard.values() if self.adapter else None
        self.adapter = registry.get(mid)
        caps = self.adapter.capabilities
        self.model_caps.setText(self.adapter.short_description)
        self.tcard.setVisible(caps.instruction)
        langs = (self.ctx.cached_presets(mid) or {}).get("languages")
        self.pcard.build(self.adapter, langs, values)
        self._load_presets()
        self._schedule_save()

    def _load_presets(self, force: bool = False) -> None:
        assert self.adapter
        cached = self.ctx.cached_presets(self.adapter.id)
        if cached and not force:
            self._fill_voices()
            return
        if self._presets_loading:
            return
        self._presets_loading = True
        self.voices_hint.setText("Reading voices from the model…")
        self._fill_voices()
        mid = self.adapter.id

        def done(ok: bool, data: dict):
            self._presets_loading = False
            if self.adapter is None or self.adapter.id != mid:
                return
            if ok:
                self.pcard.build(self.adapter, data.get("languages"), self.pcard.values())
                self._fill_voices()
            else:
                self.voices_hint.setText("Could not read voices: " + data.get("message", ""))

        self.ctx.fetch_presets(mid, done)

    def voice_options(self) -> list[VoiceOption]:
        return self.ctx.voice_options(self.adapter) if self.adapter else []

    def _fill_voices(self) -> None:
        want = self.voice_combo.currentData() or self._pending_voice
        opts = self.voice_options()
        self.voice_combo.blockSignals(True)
        self.voice_combo.clear()
        self.voice_combo.addItem("(none: every item names its voice)", "")
        for o in opts:
            self.voice_combo.addItem(o.label, o.key)
        self.voice_combo.blockSignals(False)
        self._set_default_voice(want)
        if opts:
            self.voices_hint.setText("Voice names for the JSON: " + ", ".join(o.label for o in opts))
        elif not self._presets_loading:
            self.voices_hint.setText("No voices yet.")
        self._replan()

    def _set_default_voice(self, key: str) -> None:
        i = self.voice_combo.findData(key) if key else 0
        if i >= 0:
            self.voice_combo.blockSignals(True)
            self.voice_combo.setCurrentIndex(i)
            self.voice_combo.blockSignals(False)
            self._pending_voice = ""
        else:
            self._pending_voice = key  # voices not listed yet: applied by _fill_voices

    def _on_default_voice(self) -> None:
        self._pending_voice = ""
        self._replan()

    def _resolve_voice(self, value: str) -> tuple[str, str] | None:
        v = value.strip().lower()
        for o in self.voice_options():
            if v in (o.key.lower(), o.label.lower(), o.key.split(":", 1)[1].lower()):
                return o.key, o.label
        return None

    # ================================================================ JSON -> list
    def _open_file(self) -> None:
        start = str(Path(self.json_file).parent) if self.json_file else ""
        f, _ = QFileDialog.getOpenFileName(self, "Open a JSON list", start, "JSON (*.json);;All files (*)")
        if f:
            self.load_file(Path(f))

    def load_file(self, path: Path) -> None:
        from app.core.jobs import read_text_file
        try:
            content = read_text_file(path)
        except OSError as e:
            show_error(self, "Cannot open the file", str(e))
            return
        self.json_file = str(path)
        self.base_dir.setText(str(path.parent))
        self.json_edit.setPlainText(content)
        self.show_list()

    def _on_json_edited(self) -> None:
        self._schedule_save()
        if self._restoring:
            return
        changed = self._shown_json is not None and self.json_edit.toPlainText() != self._shown_json
        src = f"{Path(self.json_file).name}: " if self.json_file else ""
        if changed:
            self.json_status.setText(src + "the JSON changed since the list was built. Click Show list to update it.")
        elif self._shown_json is None and self.json_edit.toPlainText().strip():
            self.json_status.setText(src + "click Show list to check the JSON and list its items.")
        elif self._shown_json is None:
            self.json_status.setText("")

    def show_list(self, keep_checked: bool = False) -> None:
        text = self.json_edit.toPlainText()
        res = json_batch.parse(text)
        if res.errors:
            self.json_status.setText("⚠ " + " ".join(res.errors))
            if not self._restoring:
                show_error(self, "Cannot read the JSON", "\n".join(res.errors))
            return
        old = {e.index for e in self.entries}
        self.entries = res.entries
        self._shown_json = text
        if not keep_checked:
            # a new list starts with nothing ticked; a re-shown list keeps the ticks of items still there
            idx = {e.index for e in self.entries}
            self.checked = self.checked & idx if old else set()
        idx = {e.index for e in self.entries}
        self.overrides = {k: v for k, v in self.overrides.items() if k in idx}  # edits follow the item number
        bad = sum(1 for e in res.entries if e.error)
        msg = f"{len(res.entries)} items" + (f", {bad} with errors" if bad else "")
        if res.warnings:
            msg += ". " + " ".join(res.warnings)
        src = f"{Path(self.json_file).name}: " if self.json_file else ""
        self.json_status.setText(src + msg)
        self._replan()
        self._schedule_save()

    def _base(self) -> Path:
        t = self.base_dir.text().strip()
        return Path(t) if t else self.ctx.settings.output_dir

    def _replan(self) -> None:
        if not hasattr(self, "files_lbl"):
            return
        self.planned = self._plan(self.entries, with_edits=True) if self.adapter else []
        self._fill_table()
        folders = sorted({str(p.folder) for p in self.planned if p.ok and p.folder})
        if folders:
            more = f"\n… and {len(folders) - 6} more" if len(folders) > 6 else ""
            self.files_lbl.setText("Folders:\n" + "\n".join(folders[:6]) + more)
        else:
            self.files_lbl.setText("")
        self._schedule_save()

    def _plan(self, entries: list[json_batch.Entry], with_edits: bool) -> list[json_batch.Planned]:
        """Plan the entries; with_edits applies the list edits. The file name always comes from the JSON text."""
        ov = self.overrides if with_edits else {}
        edited = []
        for e in entries:
            o = ov.get(e.index)
            if o:
                e = replace(e, voice=o.get("voice", e.voice), instruction=o.get("instruction", e.instruction),
                            seed=o.get("seed", e.seed))
            edited.append(e)
        planned = json_batch.plan(edited, base_dir=self._base(), ext=self.ctx.settings.get("output_format"),
                                  default_voice=self.voice_combo.currentData() or "",
                                  resolve_voice=self._resolve_voice)
        for p in planned:
            o = ov.get(p.entry.index)
            if o and o.get("text"):
                p.entry = replace(p.entry, text=o["text"])
        return planned

    def _fill_table(self) -> None:
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.planned))
        for r, p in enumerate(self.planned):
            e = p.entry
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
            chk.setCheckState(Qt.CheckState.Checked if e.index in self.checked else Qt.CheckState.Unchecked)
            chk.setData(Qt.ItemDataRole.UserRole, r)
            self.table.setItem(r, C_CHECK, chk)
            vals = {C_IDX: f"{e.index:03d}", C_SCENE: f"S{e.scene:02d}", C_TEXT: e.text,
                    C_VOICE: p.voice_label or e.voice or "", C_BATCH: e.batch, C_FILE: p.filename}
            for c, v in vals.items():
                it = QTableWidgetItem(v)
                it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                self.table.setItem(r, c, it)
            self.table.item(r, C_TEXT).setToolTip(e.text + (f"\n\nInstruction: {e.instruction}" if e.instruction else ""))
            if e.index in self.overrides:
                self.table.item(r, C_IDX).setText(f"✎ {e.index:03d}")
                self.table.item(r, C_IDX).setToolTip("Edited in the list (not in the JSON): "
                                                     + ", ".join(self.overrides[e.index]))
            self.table.item(r, C_FILE).setToolTip(p.path)
            self.table.setItem(r, C_STATUS, QTableWidgetItem())
            self._set_status(r)
        self.table.blockSignals(False)
        self._update_buttons()

    # ================================================================ status
    def _status(self, p: json_batch.Planned) -> tuple[str, str, str]:
        """(key, text, tooltip) for a planned row."""
        if not p.ok:
            return "error", "⚠ " + p.error, p.error
        item_id = self.queued.get(p.path.lower())
        it = self.ctx.db.get_item(item_id) if item_id else None
        if it is not None:
            if it.status == "running":
                prog = self.ctx.queue.progress_of(it.id)
                return "running", "Generating" + (f" {prog[1]}" if prog and prog[1] else "…"), ""
            if it.status == "done":
                dur = f" ({it.duration:.1f} s)" if it.duration else ""
                return "done", "Done" + dur, it.output_path or p.path
            if it.status == "failed":
                return "failed", "Failed", it.error or ""
            return it.status, it.status.capitalize(), ""
        if Path(p.path).exists():
            return "exists", "File exists", "A file with this name already exists. Queuing it overwrites it."
        return "ready", "Ready", ""

    def _set_status(self, r: int) -> None:
        if r >= len(self.planned):
            return
        key, text, tip = self._status(self.planned[r])
        it = self.table.item(r, C_STATUS)
        if it is None:
            return
        blocked = self.table.blockSignals(True)
        it.setText(text)
        it.setToolTip(tip)
        it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        t = ThemeManager.instance().t
        it.setForeground(QBrush(QColor(t.get(STATUS_TOKEN.get(key, "text"), t["text"]))))
        self.table.blockSignals(blocked)

    def _refresh_statuses(self, *_a) -> None:
        live = {path: iid for path, iid in self.queued.items() if self.ctx.db.get_item(iid) is not None}
        if live != self.queued:  # jobs deleted from the queue
            self.queued = live
            self._schedule_save()
        for r in range(len(self.planned)):
            self._set_status(r)

    def _on_queue_item(self, _job_id: int, item_id: int) -> None:
        if item_id not in self.queued.values():
            return
        for r, p in enumerate(self.planned):
            if self.queued.get(p.path.lower()) == item_id:
                self._set_status(r)

    # ================================================================ selection
    def _on_item_changed(self, it: QTableWidgetItem) -> None:
        if it.column() != C_CHECK:
            return
        r = it.row()
        if r >= len(self.planned):
            return
        ix = self.planned[r].entry.index
        if it.checkState() == Qt.CheckState.Checked:
            self.checked.add(ix)
        else:
            self.checked.discard(ix)
        self._update_buttons()
        self._schedule_save()

    def _select(self, which: str) -> None:
        if which == "all":
            self.checked = {p.entry.index for p in self.planned}
        elif which == "none":
            self.checked = set()
        else:
            self.checked = {p.entry.index for p in self.planned if p.ok and self._status(p)[0] != "done"}
        self.table.blockSignals(True)
        for r, p in enumerate(self.planned):
            self.table.item(r, C_CHECK).setCheckState(
                Qt.CheckState.Checked if p.entry.index in self.checked else Qt.CheckState.Unchecked)
        self.table.blockSignals(False)
        self._update_buttons()
        self._schedule_save()

    def _update_buttons(self) -> None:
        sel = [p for p in self.planned if p.entry.index in self.checked and p.ok]
        ok = [p for p in self.planned if p.ok]
        self.queue_sel_btn.setText(f"Queue selected ({len(sel)})")
        self.queue_all_btn.setText(f"Queue all ({len(ok)})")
        self.queue_sel_btn.setEnabled(bool(sel))
        self.queue_all_btn.setEnabled(bool(ok))
        bad = len(self.planned) - len(ok)
        self.items_title.setText(f"Items ({len(self.planned)})" + (f" · {bad} with errors" if bad else "")
                                 if self.planned else "Items")

    # ================================================================ queue
    def _queue_selected(self) -> None:
        self.queue_items([p for p in self.planned if p.entry.index in self.checked])

    def _queue_all(self) -> None:
        self.queue_items(list(self.planned))

    def queue_items(self, planned: list[json_batch.Planned], confirm: bool = True) -> int:
        if self.adapter is None:
            return 0
        if self._shown_json is not None and self.json_edit.toPlainText() != self._shown_json and confirm:
            if QMessageBox.question(self, "JSON changed", "The JSON was edited after the list was built. Queue the "
                                    "items of the list as shown?\n\n(Click No, then Show list, to use the edited "
                                    "JSON.)") != QMessageBox.StandardButton.Yes:
                return 0
        errors = [p for p in planned if not p.ok]
        busy, todo = [], []
        for p in planned:
            if not p.ok:
                continue
            key = self._status(p)[0]
            (busy if key in ("queued", "running") else todo).append((p, key))
        if not todo:
            self.result_lbl.setText("Nothing to queue: " + (f"{len(busy)} already in the queue. " if busy else "")
                                    + (f"{len(errors)} with errors." if errors else ""))
            return 0
        overwrite = sum(1 for _p, k in todo if k in ("done", "exists"))
        if overwrite and confirm:
            if QMessageBox.question(self, "Overwrite files", f"{overwrite} of these {len(todo)} files already exist "
                                    "and will be overwritten when generated. Continue?") \
                    != QMessageBox.StandardButton.Yes:
                return 0
        groups = json_batch.group_jobs([p for p, _k in todo])
        n = 0
        for g in groups:
            items = g.items()
            spec = self._spec(g, items)
            rows = []
            for i in items:
                d = dict(i.__dict__)
                o = self.overrides.get(i.line_no)  # line_no is the entry index
                if o and o.get("params"):
                    d["params"] = {**self.pcard.values(), **o["params"]}
                rows.append(d)
            _job_id, by_file = self.ctx.queue.add_or_merge_job(g.name, self.adapter.id, spec, str(g.folder), rows)
            for p in g.planned:
                if p.filename.lower() in by_file:
                    self.queued[p.path.lower()] = by_file[p.filename.lower()]
            n += len(items)
        parts = [f"Queued {n} {'file' if n == 1 else 'files'} in {len(groups)} {'job' if len(groups) == 1 else 'jobs'}."]
        if busy:
            parts.append(f"{len(busy)} skipped (already in the queue).")
        if errors:
            parts.append(f"{len(errors)} skipped (errors).")
        self.result_lbl.setText(" ".join(parts))
        self._refresh_statuses()
        self.save_state()
        return n

    def _spec(self, g: json_batch.JobGroup, items) -> dict[str, Any]:
        assert self.adapter
        return {
            "source": "json_batch",
            "json_file": self.json_file,
            "model_id": self.adapter.id,
            "mode": "table",
            "split": "line",
            "text": "",
            "rows": [{"text": i.text, "voice": i.voice_key, "instruction": i.instruction,
                      "filename": Path(i.filename).stem, "line_no": i.line_no} for i in items],
            "voices": [],
            "instruction": self.instruction.text().strip() if self.adapter.capabilities.instruction else "",
            "params": self.pcard.values(),
            "job_name": g.name,
            "subfolder": "",
            "format": self.ctx.settings.get("output_format"),
            "sample_rate": self.ctx.settings.get("sample_rate"),
            "pattern": "{index:03}_S{scene:02}_{first10}__{last10}",
        }

    # ================================================================ row actions
    def _menu(self, pos) -> None:
        r = self.table.rowAt(pos.y())
        if r < 0 or r >= len(self.planned):
            return
        p = self.planned[r]
        rows = self._target_rows(r)
        if rows == [r]:
            self.table.selectRow(r)
        many = len(rows) > 1
        ticked = [i for i, q in enumerate(self.planned) if q.entry.index in self.checked]
        m = QMenu(self)
        a_queue = m.addAction("Queue this item")
        a_queue.setEnabled(p.ok)
        a_queue_rows = m.addAction(f"Queue the {len(rows)} highlighted rows") if many else None
        m.addSeparator()
        a_delete = m.addAction(f"Delete the {len(rows)} highlighted rows" if many else "Delete")
        a_delete.setShortcut(QKeySequence(QKeySequence.StandardKey.Delete))
        a_delete_ticked = m.addAction(f"Delete the {len(ticked)} ticked items") if ticked else None
        a_edit = m.addAction("Edit…")
        a_edit.setEnabled(self.adapter is not None and not many)
        edited_rows = [i for i in rows if self.planned[i].entry.index in self.overrides]
        a_reset = m.addAction(f"Reset edits ({len(edited_rows)})" if many else "Reset edits") if edited_rows else None
        move = m.addMenu("Move")
        a_top = move.addAction("To top")
        a_up = move.addAction("Up")
        a_up.setShortcut(QKeySequence("Ctrl+Up"))
        a_down = move.addAction("Down")
        a_down.setShortcut(QKeySequence("Ctrl+Down"))
        a_bottom = move.addAction("To bottom")
        m.addSeparator()
        exists = bool(p.path) and Path(p.path).exists()
        a_play = m.addAction("Play")
        a_play.setEnabled(exists)
        a_folder = m.addAction("Open folder")
        a_folder.setEnabled(bool(p.folder))
        a_copy = m.addAction("Copy file path")
        a_copy.setEnabled(bool(p.path))
        chosen = m.exec(self.table.viewport().mapToGlobal(pos))
        if chosen is a_queue:
            self.queue_items([p])
        elif a_queue_rows is not None and chosen is a_queue_rows:
            self.queue_items([self.planned[i] for i in rows if i < len(self.planned)])
        elif chosen is a_edit:
            self._edit_row(r)
        elif a_reset is not None and chosen is a_reset:
            for i in edited_rows:
                self.overrides.pop(self.planned[i].entry.index, None)
            self._replan()
        elif chosen is a_delete:
            self._delete_rows(rows)
        elif a_delete_ticked is not None and chosen is a_delete_ticked:
            self._delete_rows(ticked)
        elif chosen in (a_top, a_up, a_down, a_bottom):
            self._move_rows(rows, {a_top: "top", a_up: "up", a_down: "down", a_bottom: "bottom"}[chosen])
        elif chosen is a_play:
            self._play_row(r)
        elif chosen is a_folder and p.folder:
            p.folder.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p.folder)))
        elif chosen is a_copy:
            QGuiApplication.clipboard().setText(p.path)

    # ================================================================ delete / reorder / clear
    def _target_rows(self, clicked: int | None = None) -> list[int]:
        """Highlighted rows; a right click outside them targets only the clicked row."""
        rows = sorted({i.row() for i in self.table.selectedIndexes() if i.row() < len(self.planned)})
        if clicked is not None and clicked not in rows:
            rows = [clicked]
        return rows

    def _set_json_undoable(self, text: str) -> None:
        cur = QTextCursor(self.json_edit.document())
        cur.select(QTextCursor.SelectionType.Document)
        cur.insertText(text)  # unlike setPlainText, Ctrl+Z in the JSON box restores the previous list

    def _apply_order(self, order: list[int], select_rows: list[int] | None = None) -> bool:
        """order: current row numbers to keep, in their new order. Rewrites the JSON, rebuilds the list."""
        if self._shown_json is None:
            return False
        if self.json_edit.toPlainText() != self._shown_json and QMessageBox.question(
                self, "JSON changed", "The JSON was edited after the list was built. Apply this change to the list "
                "as shown and drop those edits?\n\n(Ctrl+Z in the JSON box brings them back.)") \
                != QMessageBox.StandardButton.Yes:
            return False
        try:
            text = json_batch.rewrite(self._shown_json, [self.planned[r].entry.position for r in order])
        except ValueError as e:
            show_error(self, "Cannot change the list", str(e))
            return False
        if not order:  # everything deleted: an empty list is not a valid batch, so clear the tab instead
            self._clear_list(confirm=False, text=text)
            return True
        keep_ticked = [i for i, r in enumerate(order) if self.planned[r].entry.index in self.checked]
        keep_edits = {i: self.overrides[self.planned[r].entry.index] for i, r in enumerate(order)
                      if self.planned[r].entry.index in self.overrides}
        self._set_json_undoable(text)
        self.overrides = {}
        self.show_list(keep_checked=True)
        self.checked = {self.entries[i].index for i in keep_ticked if i < len(self.entries)}
        self.overrides = {self.entries[i].index: o for i, o in keep_edits.items() if i < len(self.entries)}
        self._replan()
        self.table.clearSelection()
        sm = self.table.selectionModel()
        for row in select_rows or []:
            sm.select(self.table.model().index(row, 0),
                      QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        if select_rows:
            sm.setCurrentIndex(self.table.model().index(select_rows[0], C_TEXT),
                               QItemSelectionModel.SelectionFlag.NoUpdate)
        self.save_state()
        return True

    def _delete_rows(self, rows: list[int]) -> None:
        gone = {r for r in rows if 0 <= r < len(self.planned)}
        if not gone:
            return
        if self._apply_order([r for r in range(len(self.planned)) if r not in gone]):
            n = len(gone)
            self.result_lbl.setText(f"Deleted {n} {'item' if n == 1 else 'items'} from the JSON. "
                                    "Ctrl+Z in the JSON box undoes it (then Show list).")

    def _move_rows(self, rows: list[int], where: str) -> None:
        n = len(self.planned)
        rows = [r for r in rows if 0 <= r < n]
        if not rows:
            return
        sel = set(rows)
        order = list(range(n))
        if where == "top":
            order = rows + [r for r in order if r not in sel]
        elif where == "bottom":
            order = [r for r in order if r not in sel] + rows
        elif where == "up":
            for i in range(1, n):
                if order[i] in sel and order[i - 1] not in sel:
                    order[i - 1], order[i] = order[i], order[i - 1]
        else:
            for i in range(n - 2, -1, -1):
                if order[i] in sel and order[i + 1] not in sel:
                    order[i], order[i + 1] = order[i + 1], order[i]
        if order == list(range(n)):
            return
        self._apply_order(order, [i for i, r in enumerate(order) if r in sel])

    def _clear_list(self, confirm: bool = True, text: str = "") -> None:
        if not self.entries and not self.json_edit.toPlainText().strip():
            return
        if confirm and QMessageBox.question(self, "Clear list", "Remove every item and empty the JSON?\n\n"
                                "(Ctrl+Z in the JSON box brings it back. Files already generated are kept.)") \
                != QMessageBox.StandardButton.Yes:
            return
        self.entries = []
        self.checked = set()
        self.overrides = {}
        self._shown_json = None
        self.json_file = ""
        self._set_json_undoable(text)
        self.result_lbl.setText("")
        self._replan()
        self._on_json_edited()
        self.save_state()

    def _edit_row(self, r: int) -> None:
        if self.adapter is None or not 0 <= r < len(self.planned):
            return
        p = self.planned[r]
        ix = p.entry.index
        base = next((e for e in self.entries if e.index == ix), None)
        if base is None:
            return
        o = self.overrides.get(ix, {})
        card = self.pcard.values()
        sk = next((s.key for s in self.adapter.params() if s.type == "seed"), None)
        seed = p.entry.seed if p.entry.seed is not None else (card.get(sk) if sk else None)
        dlg = ItemEditDialog(
            self.ctx, self.adapter, title=f"Edit item {ix:03d}",
            subtitle=f"{p.filename or 'no file name yet'}\nChanges stay in this list: the JSON is not modified and "
                     "the file name stays the one made from the JSON text.",
            text=p.entry.text, voice_key=p.voice_key, voice_label=p.voice_label or p.entry.voice,
            instruction=p.entry.instruction, params={**card, **(o.get("params") or {})}, seed=seed,
            instruction_placeholder=self.instruction.text().strip(),
            buttons=[("save", "Save", None), ("queue", "Save & queue", "primary")], parent=self)
        if dlg.exec() != dlg.DialogCode.Accepted or dlg.choice is None:
            return
        v = dlg.values()
        plain = self._plan([base], with_edits=False)[0]
        new: dict[str, Any] = {}
        if v["text"] != base.text:
            new["text"] = v["text"]
        if v["voice_key"] != plain.voice_key:
            new["voice"] = v["voice_key"]
        if v["instruction"] != base.instruction:
            new["instruction"] = v["instruction"]
        params = {k: val for k, val in v["params"].items() if card.get(k) != val}
        if params:
            new["params"] = params
        if sk and v["seed"] != (base.seed if base.seed is not None else card.get(sk)):
            new["seed"] = v["seed"]
        if new:
            self.overrides[ix] = new
        else:
            self.overrides.pop(ix, None)
        self._replan()
        if dlg.choice == "queue":
            row = next((q for q in self.planned if q.entry.index == ix), None)
            if row is not None:
                self.queue_items([row])
        self.save_state()

    def _play_row(self, r: int) -> None:
        if 0 <= r < len(self.planned):
            path = self.planned[r].path
            if path and Path(path).exists():
                self.ctx.player.play(path)

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Base folder", str(self._base()))
        if d:
            self.base_dir.setText(d)
            self._replan()
