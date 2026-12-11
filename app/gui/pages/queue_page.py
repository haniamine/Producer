"""Queue tab: jobs (expandable to line x voice items) with live status and actions."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QHeaderView, QMenu, QMessageBox, QStyle, QStyledItemDelegate,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from app.adapters import registry
from app.core import audio_check
from app.core.db import Item, Job
from app.gui.item_edit_dialog import ItemEditDialog
from app.gui.theme_manager import ThemeManager
from app.gui.widgets import Badge, Card, button, hbox, label, page_header, show_error

ROLE_KIND = Qt.ItemDataRole.UserRole + 1     # "job" | "item"
ROLE_ID = Qt.ItemDataRole.UserRole + 2
ROLE_PROGRESS = Qt.ItemDataRole.UserRole + 3  # float 0..1 or None
COLS = ["Job / text", "Voice", "Status", "Progress", "Audio", "Check", "Output"]
C_NAME, C_VOICE, C_STATUS, C_PROG, C_DUR, C_CHECK, C_OUT = range(7)
STATUS_TOKEN = {"done": "success", "failed": "danger", "running": "accent", "cancelled": "muted",
                "queued": "text", "partial": "warning", "paused": "warning"}


class ProgressDelegate(QStyledItemDelegate):
    def paint(self, painter: QPainter, option, index):
        frac = index.data(ROLE_PROGRESS)
        if frac is None:
            return super().paint(painter, option, index)
        t = ThemeManager.instance().t
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = option.rect.adjusted(6, 0, -6, 0)
        bar = QRectF(r.x(), r.center().y() - 3, r.width() * 0.55, 6)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(t["surface3"]))
        painter.drawRoundedRect(bar, 3, 3)
        if frac > 0:
            fill = QRectF(bar.x(), bar.y(), max(6.0, bar.width() * min(1.0, frac)), bar.height())
            painter.setBrush(QColor(t["success"] if frac >= 1 else t["accent"]))
            painter.drawRoundedRect(fill, 3, 3)
        painter.setPen(QColor(t["muted"]))
        txt = index.data(Qt.ItemDataRole.DisplayRole) or ""
        painter.drawText(QRectF(bar.right() + 8, r.y(), r.width() - bar.width() - 8, r.height()),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, txt)
        painter.restore()

    def sizeHint(self, option, index):
        s = super().sizeHint(option, index)
        return QSize(s.width(), max(s.height(), 30))


def fmt_secs(s: float | None) -> str:
    if s is None:
        return ""
    if s < 60:
        return f"{s:.1f} s"
    return f"{int(s // 60)}:{int(s % 60):02d}"


def open_path(path: str, select: bool = False) -> None:
    if select and sys.platform == "win32" and os.path.exists(path):
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        return
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


class QueuePage(QWidget):
    edit_job = Signal(int)

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.q = None
        self.job_rows: dict[int, QTreeWidgetItem] = {}
        self.item_rows: dict[int, QTreeWidgetItem] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 24)
        root.setSpacing(12)
        self.pause_btn = button("Pause queue", icon_name="pause", on_click=self._toggle_pause)
        self.summary = label("", "Muted")
        self.paused_badge = Badge("Paused", "warn")
        root.addLayout(hbox(page_header("Queue", "Jobs in progress, queued and done. The queue is saved and "
                                                 "resumes after a restart."), self.pause_btn, stretch_at=0))
        root.addLayout(hbox(self.summary, self.paused_badge, None))

        card = Card(padding=12)
        tb = []
        self.btn_play = button("Play", icon_name="play", on_click=self._play)
        self.btn_file = button("Open file", "ghost", "file", on_click=self._open_file)
        self.btn_folder = button("Open folder", "ghost", "folder", on_click=self._open_folder)
        self.btn_cancel = button("Cancel", "ghost", "cancel", on_click=self._cancel)
        self.btn_edit = button("Edit", "ghost", "edit", on_click=self._edit)
        self.btn_regen = button("Regenerate", "ghost", "refresh", on_click=self._regenerate)
        self.btn_retry = button("Retry failed", "ghost", "refresh", on_click=self._retry)
        self.btn_up = button("", "ghost", "up", on_click=lambda: self._move(-1), tooltip="Move job up")
        self.btn_down = button("", "ghost", "down", on_click=lambda: self._move(1), tooltip="Move job down")
        self.btn_delete = button("Delete", "danger", "trash", on_click=self._delete)
        tb = [self.btn_play, self.btn_file, self.btn_folder, self.btn_cancel, self.btn_edit, self.btn_regen,
              self.btn_retry, None, self.btn_up, self.btn_down, self.btn_delete]
        card.lay.addLayout(hbox(*tb, spacing=4))

        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(COLS))
        self.tree.setHeaderLabels(COLS)
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(False)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.tree.itemSelectionChanged.connect(self._update_buttons)
        self.tree.itemDoubleClicked.connect(lambda *_: self._play())
        self.tree.setItemDelegateForColumn(C_PROG, ProgressDelegate(self.tree))
        hh = self.tree.header()
        hh.setStretchLastSection(True)
        hh.setSectionResizeMode(C_NAME, QHeaderView.ResizeMode.Interactive)
        self.tree.setColumnWidth(C_NAME, 340)
        self.tree.setColumnWidth(C_VOICE, 120)
        self.tree.setColumnWidth(C_STATUS, 90)
        self.tree.setColumnWidth(C_PROG, 190)
        self.tree.setColumnWidth(C_DUR, 110)
        self.tree.setColumnWidth(C_CHECK, 70)
        self.tree.headerItem().setToolTip(C_CHECK, "Audio check of each finished file: ⚠ = worth listening to "
                                                   "(cut ending, tone off, abrupt join). Hover for details.")
        card.lay.addWidget(self.tree, 1)
        self.empty_lbl = label("No jobs yet. Create one in the Create tab.", "Muted")
        self.empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card.lay.addWidget(self.empty_lbl)
        root.addWidget(card, 1)
        ThemeManager.instance().changed.connect(lambda _m: self.rebuild())

    def bind(self) -> None:
        """Connect to the queue manager (created in ctx.start())."""
        self.q = self.ctx.queue
        self.q.jobs_changed.connect(self.rebuild)
        self.q.job_changed.connect(self._update_job)
        self.q.item_changed.connect(self._update_item)
        self.q.paused_changed.connect(lambda _p: self._update_summary())
        self.rebuild()

    def on_shown(self) -> None:
        self._update_summary()

    # ------------------------------------------------------------------ view
    def rebuild(self) -> None:
        if self.q is None:
            return
        expanded = {jid for jid, it in self.job_rows.items() if it.isExpanded()}
        sel = self._selected()
        self.tree.clear()
        self.job_rows.clear()
        self.item_rows.clear()
        for job in self.ctx.db.list_jobs():
            jrow = QTreeWidgetItem()
            jrow.setData(0, ROLE_KIND, "job")
            jrow.setData(0, ROLE_ID, job.id)
            f = jrow.font(0)
            f.setBold(True)
            jrow.setFont(0, f)
            self.tree.addTopLevelItem(jrow)
            self.job_rows[job.id] = jrow
            items = self.ctx.db.list_items(job.id)
            for it in items:
                irow = QTreeWidgetItem(jrow)
                irow.setData(0, ROLE_KIND, "item")
                irow.setData(0, ROLE_ID, it.id)
                self.item_rows[it.id] = irow
                self._fill_item(irow, it)
            self._fill_job(jrow, job)
            self._fill_checks(job.id, items)
            jrow.setExpanded(job.id in expanded or job.status == "running")
        if sel:
            kind, rid = sel
            row = (self.job_rows if kind == "job" else self.item_rows).get(rid)
            if row:
                self.tree.setCurrentItem(row)
        self.empty_lbl.setVisible(not self.job_rows)
        self.tree.setVisible(bool(self.job_rows))
        self._update_summary()
        self._update_buttons()

    def _color(self, status: str) -> QBrush:
        return QBrush(QColor(ThemeManager.instance().t[STATUS_TOKEN.get(status, "text")]))

    def _fill_job(self, row: QTreeWidgetItem, job: Job) -> None:
        items = self.ctx.db.list_items(job.id)
        done = sum(1 for i in items if i.status == "done")
        voices = len({i.voice_key for i in items})
        status = job.status
        if status == "queued" and self.q.paused:
            status = "paused"
        audio = sum(i.duration or 0 for i in items if i.status == "done")
        running_frac = sum((self.q.progress_of(i.id) or (0, ""))[0] for i in items if i.status == "running")
        row.setText(C_NAME, job.name)
        row.setToolTip(C_NAME, f"{job.name}\nModel: {job.model_id}\n{len(items)} files")
        row.setText(C_VOICE, f"{voices} voice{'s' if voices != 1 else ''}")
        row.setText(C_STATUS, status)
        row.setForeground(C_STATUS, self._color(status))
        row.setData(C_PROG, ROLE_PROGRESS, (done + running_frac) / len(items) if items else 0.0)
        row.setText(C_PROG, f"{done}/{len(items)}")
        row.setText(C_DUR, fmt_secs(audio) if audio else "")
        row.setText(C_OUT, job.output_dir)
        row.setToolTip(C_OUT, job.output_dir)

    def _fill_item(self, row: QTreeWidgetItem, it: Item) -> None:
        row.setText(C_NAME, f"{it.idx:>3}.  {it.text}")
        row.setToolTip(C_NAME, it.text + (f"\nInstruction: {it.instruction}" if it.instruction else ""))
        row.setText(C_VOICE, it.voice_label)
        row.setText(C_STATUS, it.status)
        row.setForeground(C_STATUS, self._color(it.status))
        prog = self.q.progress_of(it.id) if it.status == "running" else None
        if prog:
            row.setData(C_PROG, ROLE_PROGRESS, prog[0])
            row.setText(C_PROG, prog[1])
        elif it.status == "done":
            row.setData(C_PROG, ROLE_PROGRESS, 1.0)
            row.setText(C_PROG, f"{it.gen_seconds:.1f} s" if it.gen_seconds else "done")
            row.setToolTip(C_PROG, "Generation time (a batch's time is split evenly across its items)"
                           if it.gen_seconds else "")
        else:
            row.setData(C_PROG, ROLE_PROGRESS, None)
            row.setText(C_PROG, "")
        row.setText(C_DUR, fmt_secs(it.duration))
        if it.status == "failed":
            row.setText(C_OUT, it.error or "failed")
            row.setForeground(C_OUT, self._color("failed"))
            row.setToolTip(C_OUT, f"{it.error}\n\n{it.error_details or ''}"[:3000])
        else:
            row.setText(C_OUT, it.filename)
            row.setForeground(C_OUT, self._color("text"))
            row.setToolTip(C_OUT, it.output_path or it.filename)

    def _fill_checks(self, job_id: int, items: list[Item] | None = None) -> None:
        """Check column of a job and its items (flags depend on the neighbouring clips, so all are refreshed)."""
        items = items if items is not None else self.ctx.db.list_items(job_id)
        fl = audio_check.flags(items)
        for it in items:
            row = self.item_rows.get(it.id)
            if row is None:
                continue
            info = it.check_info() if it.status == "done" else {}
            reasons = fl.get(it.id)
            text, token = audio_check.summary(reasons, bool(info))
            row.setText(C_CHECK, text)
            row.setForeground(C_CHECK, self._color_token(token))
            if reasons:
                row.setToolTip(C_CHECK, "\n".join("• " + r for r in reasons) + "\n\n" + audio_check.ADVICE)
            elif info:
                bits = []
                if info.get("final_lufs") is not None:
                    bits.append(f"Loudness {info.get('lufs')} → {info.get('final_lufs')} LUFS")
                elif info.get("lufs") is not None:
                    bits.append(f"Loudness {info.get('lufs')} LUFS")
                if info.get("pitch_hz"):
                    bits.append(f"Pitch {info['pitch_hz']:.0f} Hz (start {info.get('start_hz') or 0:.0f}, "
                                f"end {info.get('end_hz') or 0:.0f})")
                if info.get("end_decay_ms") is not None:
                    bits.append(f"Ending fades over {info['end_decay_ms']} ms")
                if info.get("silence_ms"):
                    bits.append(f"{info['silence_ms']} ms of silence added")
                row.setToolTip(C_CHECK, "Looks fine.\n" + "\n".join(bits))
            else:
                row.setToolTip(C_CHECK, "")
        jrow = self.job_rows.get(job_id)
        if jrow is not None:
            n = len(fl)
            jrow.setText(C_CHECK, f"⚠ {n}" if n else "")
            jrow.setForeground(C_CHECK, self._color_token("warning"))
            jrow.setToolTip(C_CHECK, f"{n} file{'s' if n != 1 else ''} worth listening to (expand the job and hover "
                                     "the ⚠ for details)." if n else "")

    def _color_token(self, token: str) -> QBrush:
        return QBrush(QColor(ThemeManager.instance().t[token]))

    def _update_job(self, job_id: int) -> None:
        row = self.job_rows.get(job_id)
        job = self.ctx.db.get_job(job_id)
        if row is None or job is None:
            self.rebuild()
            return
        self._fill_job(row, job)
        if job.status == "running" and not row.isExpanded():
            row.setExpanded(True)
        self._update_summary()
        self._update_buttons()

    def _update_item(self, job_id: int, item_id: int) -> None:
        row = self.item_rows.get(item_id)
        it = self.ctx.db.get_item(item_id)
        if row is None or it is None:
            return
        self._fill_item(row, it)
        jrow, job = self.job_rows.get(job_id), self.ctx.db.get_job(job_id)
        if jrow and job:
            self._fill_job(jrow, job)
        if it.status in ("done", "running"):
            self._fill_checks(job_id)
        if self._selected() == ("item", item_id):
            self._update_buttons()

    def _update_summary(self) -> None:
        if self.q is None:
            return
        jobs = self.ctx.db.list_jobs()
        counts = {}
        for j in jobs:
            counts[j.status] = counts.get(j.status, 0) + 1
        parts = [f"{len(jobs)} job{'s' if len(jobs) != 1 else ''}"]
        for k in ("running", "queued", "done", "partial", "failed", "cancelled"):
            if counts.get(k):
                parts.append(f"{counts[k]} {k}")
        self.summary.setText("  ·  ".join(parts))
        paused = self.q.paused
        self.paused_badge.setVisible(paused)
        self.pause_btn.setText("Resume queue" if paused else "Pause queue")
        self.pause_btn.set_icon_name("play" if paused else "pause")
        self.pause_btn.setProperty("kind", "primary" if paused else None)
        self.pause_btn.style().unpolish(self.pause_btn)
        self.pause_btn.style().polish(self.pause_btn)
        self.pause_btn._kind = "primary" if paused else None
        self.pause_btn._refresh()

    # -------------------------------------------------------------- selection
    def _selected(self) -> tuple[str, int] | None:
        it = self.tree.currentItem()
        if it is None:
            return None
        return it.data(0, ROLE_KIND), int(it.data(0, ROLE_ID))

    def _sel_job_item(self) -> tuple[Job | None, Item | None]:
        sel = self._selected()
        if not sel:
            return None, None
        kind, rid = sel
        if kind == "job":
            return self.ctx.db.get_job(rid), None
        it = self.ctx.db.get_item(rid)
        return (self.ctx.db.get_job(it.job_id) if it else None), it

    def _update_buttons(self) -> None:
        job, item = self._sel_job_item()
        has = job is not None
        out_file = item.output_path if item and item.output_path and os.path.exists(item.output_path) else None
        if job and not item:
            done_items = [i for i in self.ctx.db.list_items(job.id) if i.output_path and os.path.exists(i.output_path)]
            out_file = done_items[0].output_path if done_items else None
        st = (item.status if item else job.status) if has else ""
        self.btn_play.setEnabled(bool(out_file))
        self.btn_file.setEnabled(bool(out_file))
        self.btn_folder.setEnabled(has)
        self.btn_cancel.setEnabled(st in ("queued", "running"))
        self.btn_edit.setEnabled(has and (item is None or item.status != "running"))
        self.btn_regen.setEnabled(has and st != "running" if item else has)
        self.btn_retry.setEnabled(has and item is None and job.status in ("failed", "partial", "cancelled"))
        self.btn_up.setEnabled(has and item is None)
        self.btn_down.setEnabled(has and item is None)
        self.btn_delete.setEnabled(has and item is None)
        self.btn_cancel.setText("Cancel item" if item else "Cancel job")
        self.btn_regen.setText("Regenerate item" if item else "Regenerate")
        self.btn_edit.setText("Edit item" if item else "Edit")
        self.btn_edit.setToolTip("Change this file's text, voice, tone or parameters and generate it again "
                                 "(same name, same folder)" if item else "Open the job in the Create tab")

    def _menu(self, pos) -> None:
        row = self.tree.itemAt(pos)
        if row is None:
            return
        self.tree.setCurrentItem(row)
        self._update_buttons()
        m = QMenu(self)
        for b in (self.btn_play, self.btn_file, self.btn_folder, None, self.btn_cancel, self.btn_edit, self.btn_regen,
                  self.btn_retry, None, self.btn_up, self.btn_down, None, self.btn_delete):
            if b is None:
                m.addSeparator()
                continue
            text = b.text() or b.toolTip()
            act = m.addAction(b.icon(), text)
            act.setEnabled(b.isEnabled())
            act.triggered.connect(b.click)
        m.exec(self.tree.viewport().mapToGlobal(pos))

    # ---------------------------------------------------------------- actions
    def _first_output(self) -> str | None:
        job, item = self._sel_job_item()
        if item:
            return item.output_path if item.output_path and os.path.exists(item.output_path) else None
        if job:
            for i in self.ctx.db.list_items(job.id):
                if i.output_path and os.path.exists(i.output_path):
                    return i.output_path
        return None

    def _play(self) -> None:
        p = self._first_output()
        if p:
            self.ctx.player.play(p)

    def _open_file(self) -> None:
        p = self._first_output()
        if p:
            open_path(p)

    def _open_folder(self) -> None:
        job, item = self._sel_job_item()
        if not job:
            return
        if item and item.output_path and os.path.exists(item.output_path):
            open_path(item.output_path, select=True)
            return
        Path(job.output_dir).mkdir(parents=True, exist_ok=True)
        open_path(job.output_dir)

    def _cancel(self) -> None:
        job, item = self._sel_job_item()
        if item:
            self.q.cancel_item(item.id)
        elif job:
            self.q.cancel_job(job.id)

    def _edit(self) -> None:
        job, item = self._sel_job_item()
        if job and not item:
            self.edit_job.emit(job.id)
        elif job and item and item.status != "running":
            self._edit_item(job, item)

    def _edit_item(self, job: Job, item: Item) -> None:
        try:
            adapter = registry.get(job.model_id)
        except KeyError:
            show_error(self, "Cannot edit", f"The model {job.model_id} is not available.")
            return
        params = {**adapter.default_params(), **(job.spec.get("params") or {}), **item.param_overrides()}
        exists = bool(item.output_path) and os.path.exists(item.output_path)
        dlg = ItemEditDialog(
            self.ctx, adapter, title=f"Edit item #{item.idx}",
            subtitle=f"{job.name} · {item.filename}\nSaved with the same file name in {job.output_dir}"
                     + (": the current audio is overwritten." if exists else "."),
            text=item.text, voice_key=item.voice_key, voice_label=item.voice_label,
            instruction=item.instruction or job.spec.get("instruction", ""), params=params, seed=item.seed,
            buttons=[("queue", "Save & queue", None), ("now", "Save & regenerate now", "primary")], parent=self)
        if dlg.exec() != dlg.DialogCode.Accepted or dlg.choice is None:
            return
        cur = self.ctx.db.get_item(item.id)
        if cur is None:
            return  # job deleted meanwhile
        if cur.status == "running" and QMessageBox.question(
                self, "Item is generating", "This item started generating meanwhile. Stop it and use the new "
                "settings?") != QMessageBox.StandardButton.Yes:
            return
        v = dlg.values()
        self.q.edit_item(item.id, text=v["text"], voice_key=v["voice_key"], voice_label=v["voice_label"],
                         instruction=v["instruction"], params=v["params"], seed=v["seed"],
                         priority=dlg.choice == "now")
        self.summary.setText(f"Item #{item.idx} saved and "
                             + ("queued first." if dlg.choice == "now" else "queued."))

    def _regenerate(self) -> None:
        job, item = self._sel_job_item()
        if not job:
            return
        box = QMessageBox(self)
        box.setWindowTitle("Regenerate")
        target = f"item #{item.idx}" if item else f"all {len(self.ctx.db.list_items(job.id))} files of “{job.name}”"
        box.setText(f"Regenerate {target} with the same settings?\nExisting output files will be overwritten.")
        cb = QCheckBox("Use new random seeds (different takes)")
        cb.setChecked(True)
        box.setCheckBox(cb)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        self.q.requeue(job.id, [item.id] if item else None, new_seed=cb.isChecked())

    def _retry(self) -> None:
        job, item = self._sel_job_item()
        if job and not item:
            n = self.q.requeue(job.id, only_unfinished=True)
            self.summary.setText(f"Re-queued {n} failed / cancelled item(s).")

    def _move(self, delta: int) -> None:
        job, item = self._sel_job_item()
        if job and not item:
            self.q.move_job(job.id, delta)

    def _delete(self) -> None:
        job, item = self._sel_job_item()
        if not job or item:
            return
        box = QMessageBox(self)
        box.setWindowTitle("Delete job")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(f"Delete the job “{job.name}” from the queue?")
        cb = QCheckBox("Also delete its generated audio files")
        box.setCheckBox(cb)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        errors = self.q.delete_job(job.id, cb.isChecked())
        if errors:
            show_error(self, "Some files could not be deleted", "The job was removed, but some files remain.",
                       "\n".join(errors))

    def _toggle_pause(self) -> None:
        self.q.set_paused(not self.q.paused)
